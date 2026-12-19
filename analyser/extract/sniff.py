"""File type identification by content (magic bytes + light structural checks).

No libmagic: an own signature table so it runs anywhere (Windows included).
`sniff()` never raises.
"""
from __future__ import annotations

import io
import os
import re
import struct
import zipfile
from typing import BinaryIO, Callable, Optional

from .model import TypeInfo
from .textutil import decode_bytes, looks_binary

# kind -> (mime, category, container, aliases)
TYPES: dict[str, tuple[str, str, Optional[str], tuple[str, ...]]] = {
    "pdf": ("application/pdf", "PDF", None, ()),
    "doc": ("application/msword", "Word Processing", None, ("dot", "wps")),
    "xls": ("application/vnd.ms-excel", "Spreadsheet", None, ("xlt", "xla")),
    "ppt": ("application/vnd.ms-powerpoint", "Presentation", None, ("pps", "pot")),
    "msg": ("application/vnd.ms-outlook", "Email", "msg", ("oft",)),
    "ole": ("application/x-ole-storage", "Data File", None, ("db", "msi", "vsd", "pub", "mpp", "xlsb", "thumbs")),
    "ooxml-enc": ("application/x-encrypted-office", "Encrypted", None,
                  ("docx", "xlsx", "pptx", "docm", "xlsm", "pptm", "doc", "xls", "ppt")),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "Word Processing", None,
             ("docm", "dotx", "dotm")),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "Spreadsheet", None,
             ("xlsm", "xltx", "xltm", "xlam")),
    "pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation", "Presentation", None,
             ("pptm", "ppsx", "ppsm", "potx", "potm")),
    "odt": ("application/vnd.oasis.opendocument.text", "Word Processing", None, ("ott",)),
    "ods": ("application/vnd.oasis.opendocument.spreadsheet", "Spreadsheet", None, ("ots",)),
    "odp": ("application/vnd.oasis.opendocument.presentation", "Presentation", None, ("otp",)),
    "odg": ("application/vnd.oasis.opendocument.graphics", "Picture", None, ()),
    "epub": ("application/epub+zip", "Word Processing", None, ()),
    "zip": ("application/zip", "Archive", "zip", ("zipx",)),
    "jar": ("application/java-archive", "Executable", None, ("war", "ear")),
    "apk": ("application/vnd.android.package-archive", "Executable", None, ("xapk", "aab")),
    "ipa": ("application/x-ios-app", "Executable", None, ()),
    "7z": ("application/x-7z-compressed", "Archive", "7z", ()),
    "rar": ("application/vnd.rar", "Archive", "rar", ()),
    "tar": ("application/x-tar", "Archive", "tar", ()),
    "gz": ("application/gzip", "Archive", "gzip", ("tgz", "gzip")),
    "bz2": ("application/x-bzip2", "Archive", "bzip2", ("tbz", "tbz2", "bzip2")),
    "xz": ("application/x-xz", "Archive", "xz", ("txz",)),
    "cab": ("application/vnd.ms-cab-compressed", "Archive", "cab", ()),
    "iso": ("application/x-iso9660-image", "Archive", "iso", ("udf",)),
    "zst": ("application/zstd", "Archive", "zstd", ("tzst", "zstd")),
    "arj": ("application/x-arj", "Archive", "arj", ()),
    "lzh": ("application/x-lzh-compressed", "Archive", "lzh", ("lha",)),
    "wim": ("application/x-ms-wim", "Archive", "wim", ("swm", "esd")),
    "dmg": ("application/x-apple-diskimage", "Archive", "dmg", ("smi",)),
    "xar": ("application/x-xar", "Archive", "xar", ("pkg", "xip")),
    "cpio": ("application/x-cpio", "Archive", "cpio", ()),
    "ar": ("application/x-archive", "Archive", "ar", ("deb", "a", "udeb")),
    "rpm": ("application/x-rpm", "Archive", "rpm", ()),
    "z": ("application/x-compress", "Archive", "z", ("taz",)),
    "split": ("application/x-split-archive", "Archive", "split", ()),
    "ufdr": ("application/x-cellebrite-ufdr", "Archive", "ufdr", ()),
    "ad1": ("application/x-accessdata-ad1", "Archive", "ad1", tuple(f"ad{i}" for i in range(2, 100))),
    "l01": ("application/x-ewf-logical", "Archive", "ewf_logical",
            ("lx01", "e01", "ex01") + tuple(f"l{i:02d}" for i in range(2, 100))),
    "olm": ("application/x-outlook-mac-archive", "Mail Store", "olm", ()),
    "msf": ("application/x-mozilla-mork", "Data File", None, ()),
    "jpg": ("image/jpeg", "Picture", None, ("jpeg", "jpe", "jfif")),
    "png": ("image/png", "Picture", None, ()),
    "gif": ("image/gif", "Picture", None, ()),
    "webp": ("image/webp", "Picture", None, ()),
    "bmp": ("image/bmp", "Picture", None, ("dib",)),
    "tif": ("image/tiff", "Picture", None, ("tiff", "dng", "nef", "cr2", "arw")),
    "heic": ("image/heic", "Picture", None, ("heif", "hif")),
    "avif": ("image/avif", "Picture", None, ()),
    "psd": ("image/vnd.adobe.photoshop", "Picture", None, ("psb",)),
    "cr3": ("image/x-canon-cr3", "Picture", None, ()),
    "jp2": ("image/jp2", "Picture", None, ("j2k", "jpf", "jpx", "j2c")),
    "ico": ("image/x-icon", "Picture", None, ("cur",)),
    "svg": ("image/svg+xml", "Picture", None, ()),
    "mp4": ("video/mp4", "Video", None, ("m4v",)),
    "mov": ("video/quicktime", "Video", None, ("qt",)),
    "3gp": ("video/3gpp", "Video", None, ("3g2",)),
    "avi": ("video/x-msvideo", "Video", None, ()),
    "mkv": ("video/x-matroska", "Video", None, ("mka",)),
    "webm": ("video/webm", "Video", None, ()),
    "wmv": ("video/x-ms-asf", "Video", None, ("asf", "wma")),
    "flv": ("video/x-flv", "Video", None, ()),
    "mpg": ("video/mpeg", "Video", None, ("mpeg", "vob", "ts")),
    "mp3": ("audio/mpeg", "Audio", None, ()),
    "wav": ("audio/wav", "Audio", None, ()),
    "ogg": ("audio/ogg", "Audio", None, ("oga", "opus")),
    "flac": ("audio/flac", "Audio", None, ()),
    "m4a": ("audio/mp4", "Audio", None, ("m4b", "m4r")),
    "aac": ("audio/aac", "Audio", None, ()),
    "amr": ("audio/amr", "Audio", None, ("awb", "3ga")),
    "aiff": ("audio/aiff", "Audio", None, ("aif", "aifc")),
    "sqlite": ("application/vnd.sqlite3", "Database", None, ("db", "sqlite3", "sqlitedb", "db3", "")),
    "pst": ("application/vnd.ms-outlook-pst", "Mail Store", "pst", ("ost",)),
    "mbox": ("application/mbox", "Mail Store", "mbox", ("mbx", "")),
    "eml": ("message/rfc822", "Email", "eml", ("msg", "emlx", "")),
    "mht": ("multipart/related", "Web Page", None, ("mhtml",)),
    "html": ("text/html", "Web Page", None, ("htm", "xhtml", "shtml", "php", "asp", "aspx", "jsp")),
    "xml": ("application/xml", "Data File", None,
            ("plist", "kml", "gpx", "tcx", "config", "xaml", "rss", "atom", "xsd", "xsl", "xslt", "resx",
             "csproj", "vbproj", "manifest", "wsdl", "nfo", "xmp", "opf", "ncx", "rdf", "dae")),
    "json": ("application/json", "Data File", None, ("geojson", "har", "jsonl", "ndjson", "map", "webmanifest")),
    "csv": ("text/csv", "Spreadsheet", None, ("tsv", "tab", "psv")),
    "vcf": ("text/vcard", "Contacts", None, ("vcard",)),
    "ics": ("text/calendar", "Calendar", None, ("ical", "ifb", "vcs")),
    "rtf": ("application/rtf", "Word Processing", None, ()),
    "txt": ("text/plain", "Text", None, ()),
    "log": ("text/x-log", "Log", None, ("txt",)),
    "exe": ("application/vnd.microsoft.portable-executable", "Executable", None,
            ("dll", "sys", "ocx", "scr", "cpl", "drv", "efi", "com", "mui", "ax", "pyd", "node")),
    "elf": ("application/x-elf", "Executable", None, ("so", "o", "ko", "bin", "")),
    "macho": ("application/x-mach-binary", "Executable", None, ("dylib", "bundle", "")),
    "evtx": ("application/x-ms-evtx", "Log", None, ()),
    "regf": ("application/x-ms-registry", "Data File", None, ("dat", "hve", "")),
    "plist": ("application/x-bplist", "Data File", None, ()),
    "lnk": ("application/x-ms-shortcut", "Data File", None, ()),
    "swf": ("application/x-shockwave-flash", "Executable", None, ()),
    # --- mobile extraction containers (analyser/ingest/logical/{clbx,ufd,itunes_backup,adb_backup}.py) ---
    "clbx": ("application/x-cellebrite-clbx", "Archive", "clbx", ("zip",)),
    "ufd": ("application/x-cellebrite-ufd", "Archive", "ufd", ("txt",)),
    "ufdx": ("application/x-cellebrite-ufdx", "Archive", "ufd", ("xml",)),
    "itunes_zip": ("application/x-itunes-backup+zip", "Archive", "itunes_backup", ("zip",)),
    "itunes_manifest": ("application/x-itunes-backup-manifest", "Archive", "itunes_manifest", ("plist",)),
    "ab": ("application/x-android-backup", "Archive", "adb_backup", ()),
    # Huawei HiSuite / KoBackup backups (analyser/ingest/logical/huawei_backup.py)
    "huawei_zip": ("application/x-huawei-backup+zip", "Archive", "huawei_backup", ("zip",)),
    "huawei_info": ("application/x-huawei-backup-info", "Archive", "huawei_backup_info", ("xml",)),
    # Oxygen Forensic backups (analyser/ingest/logical/oxygen.py; reverse-engineered, see its docstring)
    "ofb": ("application/x-oxygen-forensic-backup", "Archive", "oxygen_backup", ("ofbx", "ofbr")),
}

# Document-format families (analyser/extract/formats): extra kinds and aliases
from . import formats as _formats  # noqa: E402

for _k, _v in _formats.KIND_TYPES.items():
    TYPES.setdefault(_k, _v)
for _k, _al in _formats.ODF_EXTRA.items():
    _m, _c, _ct, _a = TYPES[_k]
    TYPES[_k] = (_m, _c, _ct, tuple(_a) + tuple(_al))

# Text-family kinds: any "text-like" extension is acceptable for these.
TEXT_KINDS = {"txt", "log", "csv", "json", "xml", "html", "vcf", "ics", "rtf", "eml", "mbox", "mht", "svg", "md",
              "adoc", "rst", "tex", "ipynb", "fodt", "fods", "fodp", "fodg", "wordml", "spreadsheetml", "uof",
              "fb2", "mif"}

TEXT_EXTS = {
    "txt", "text", "log", "csv", "tsv", "md", "markdown", "rst", "ini", "cfg", "conf", "config", "properties",
    "yaml", "yml", "toml", "json", "xml", "html", "htm", "xhtml", "js", "mjs", "ts", "tsx", "jsx", "css", "scss",
    "less", "py", "java", "c", "h", "cpp", "hpp", "cc", "cs", "go", "rs", "rb", "php", "pl", "sh", "bat", "cmd",
    "ps1", "psm1", "vbs", "sql", "r", "m", "swift", "kt", "scala", "lua", "tex", "bib", "srt", "vtt", "sub",
    "nfo", "diz", "asc", "pem", "crt", "key", "pub", "eml", "mbox", "vcf", "ics", "rtf", "url", "lst", "out",
    "err", "dat", "tmp", "bak", "old", "inf", "reg", "gitignore", "env", "lock", "plist", "svg", "kml", "gpx",
    "msg", "jsonl", "ndjson", "har", "ttl", "mht", "mhtml", "readme", "me", "1st", "chat", "mail", "emlx",
}

# Every extension we "know" -> its kind (for ext-only fallbacks and mismatch logic).
EXT_KIND: dict[str, str] = {}
for _k, (_m, _c, _ct, _al) in TYPES.items():
    if _k in ("ooxml-enc", "ole", "log", "mbox", "eml", "sqlite", "elf", "macho", "regf"):
        continue
    EXT_KIND.setdefault(_k, _k)
    for _a in _al:
        if _a:
            EXT_KIND.setdefault(_a, _k)
EXT_KIND.update({"eml": "eml", "emlx": "eml", "mbox": "mbox", "mbx": "mbox", "log": "log", "sqlite": "sqlite",
                 "sqlite3": "sqlite", "db3": "sqlite", "so": "elf", "dylib": "macho", "plist": "xml"})
EXT_KIND.update(_formats.EXT_ALIASES)
for _k, _al in _formats.ODF_EXTRA.items():
    for _a in _al:
        EXT_KIND[_a] = _k

ZIP_FAMILY = {"docx", "xlsx", "pptx", "odt", "ods", "odp", "odg", "epub", "jar", "apk", "ipa", "zip", "xlsb", "xps",
              "vsdx", "hwpx", "idml", "odb", "pages", "numbers", "key"}
OLE_FAMILY = {"doc", "xls", "ppt", "msg", "ole", "ooxml-enc", "pub", "vsd", "hwp", "mpp", "wps"}


def _ext_of(name: str) -> str:
    base = os.path.basename(name.replace("\\", "/"))
    if "." not in base.strip("."):
        return ""
    return base.rsplit(".", 1)[1].lower()


def _mk(kind: str, ext: str, **kw) -> TypeInfo:
    mime, cat, cont, _al = TYPES[kind]
    canon = kind
    if kind == "ooxml-enc":
        canon = ext if ext in ("docx", "xlsx", "pptx", "docm", "xlsm", "pptm", "xlsb", "doc", "xls", "ppt", "pps",
                               "dotx", "xltx", "potx", "dot", "xlt", "pot") else "docx"
    ti = TypeInfo(mime=mime, category=cat, ext=canon, container=cont)
    for k, v in kw.items():
        setattr(ti, k, v)
    return ti


def _mismatch(kind: str, ext: str) -> bool:
    if not ext or kind in ("", "unknown"):
        return False
    if ext == kind or ext in TYPES[kind][3]:
        return False
    if kind in TEXT_KINDS or kind == "txt":
        # Text content: only a mismatch if the extension claims a binary type.
        known = EXT_KIND.get(ext)
        if known is None or known in TEXT_KINDS or known in ("txt", "log") or ext in TEXT_EXTS:
            return False
        return True
    if kind == "zip" and EXT_KIND.get(ext) in ZIP_FAMILY:
        return False
    if kind in OLE_FAMILY and EXT_KIND.get(ext) in OLE_FAMILY:
        return False
    if kind in ("mp4", "mov", "m4a", "3gp") and EXT_KIND.get(ext) in ("mp4", "mov", "m4a", "3gp"):
        return False
    if kind in ("gz", "bz2", "xz") and ext in ("tgz", "tbz", "tbz2", "txz", "tar"):
        return False
    if kind == "sqlite" and ext in ("db", "sqlite", "sqlitedb", "sqlite3", "db3", "data", "storedata", "localstorage"):
        return False
    return True


# ----------------------------------------------------------------- binary sigs

def _ftyp(head: bytes) -> Optional[str]:
    if len(head) < 12 or head[4:8] != b"ftyp":
        return None
    brand = head[8:12]
    brands = {brand}
    try:
        size = struct.unpack(">I", head[:4])[0]
        for i in range(16, min(size, 64), 4):
            brands.add(head[i:i + 4])
    except struct.error:
        pass
    if brand in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"):
        return "avif" if b"avif" in brands else "heic"
    if brand in (b"avif", b"avis"):
        return "avif"
    if brand == b"crx ":
        return "cr3"   # Canon CR3 raw photo (ISO-BMFF), not a video
    if brand == b"qt  ":
        return "mov"
    if brand in (b"M4A ", b"M4B ", b"M4P "):
        return "m4a"
    if brand.startswith(b"3g"):
        return "3gp"
    return "mp4"


def _bom_text(h: bytes) -> bool:
    enc = "utf-16-le" if h[:2] == b"\xff\xfe" else "utf-16-be"
    t = h[2:4096 + 2]
    t = t[: len(t) & ~1].decode(enc, "replace")
    return bool(t) and sum(1 for ch in t if ch.isprintable() or ch in "\r\n\t") >= 0.9 * len(t)


def _binary_kind(head: bytes) -> Optional[str]:
    h = head
    if h[:3] == b"\xef\xbb\xbf" or (h[:2] in (b"\xff\xfe", b"\xfe\xff") and h[:4] not in (b"\xff\xfe\x00\x00",)
                                     and _bom_text(h)) or h[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
        return None   # Unicode text with a byte-order mark (FF FE looks like an MPEG/AAC frame sync)
    if h.startswith((b"ADSEGMENTEDFILE\x00", b"ADCRYPT\x00")):
        return "ad1"   # AccessData AD1 logical image / ADCRYPT-encrypted (analyser/ingest/logical/ad1.py)
    if h.startswith((b"LVF\x09\x0d\x0a\xff\x00", b"LEF2\r\n\x81\x00", b"EVF\x09\x0d\x0a\xff\x00")):
        from analyser.ingest.logical.ewf_logical import head_kind as _ewf_logical
        if _ewf_logical(h):
            return "l01"   # EnCase logical evidence L01/Lx01 (E01 disk images are not containers)
    if h.startswith(b"ANDROID BACKUP\n"):
        return "ab"    # Android adb backup (analyser/ingest/logical/adb_backup.py)
    if b"\nANDROID BACKUP\n" in h[:8192]:   # vendor text header + ADB stream (Xiaomi MIUI .bak)
        from analyser.ingest.logical.adb_backup import find_stream_offset
        if find_stream_offset(h):
            return "ab"
    if h.startswith(b"%PDF-") or (b"%PDF-" in h[:1024]):
        return "pdf"
    if h.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole"
    if h.startswith(b"PK\x03\x04") or h.startswith(b"PK\x05\x06") or h.startswith(b"PK\x07\x08"):
        return "zip"
    if h.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if h.startswith(b"Rar!\x1a\x07"):
        return "rar"
    if len(h) >= 262 and h[257:262] == b"ustar":
        return "tar"
    if h.startswith(b"\x1f\x8b"):
        return "gz"
    if h.startswith(b"BZh") and len(h) > 3 and h[3:4] in b"123456789":
        return "bz2"
    if h.startswith(b"\xfd7zXZ\x00"):
        return "xz"
    if h.startswith(b"MSCF\x00\x00\x00\x00"):
        return "cab"
    if h.startswith(b"\x28\xb5\x2f\xfd"):
        return "zst"
    if h.startswith(b"\x60\xea") and len(h) > 10:
        return "arj"
    if len(h) >= 7 and h[2:5] == b"-lh" and h[6:7] == b"-":
        return "lzh"
    if h.startswith(b"MSWIM\x00\x00\x00"):
        return "wim"
    if h.startswith(b"xar!"):
        return "xar"
    if h[:6] in (b"070701", b"070702", b"070707") or h[:2] in (b"\xc7\x71", b"\x71\xc7"):
        return "cpio"
    if h.startswith(b"!<arch>\n"):
        return "ar"
    if h.startswith(b"\xed\xab\xee\xdb"):
        return "rpm"
    if h.startswith(b"\x1f\x9d"):
        return "z"
    if h.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if h.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if h.startswith(b"GIF87a") or h.startswith(b"GIF89a"):
        return "gif"
    if h.startswith(b"RIFF") and len(h) >= 12:
        sub = h[8:12]
        if sub == b"WEBP":
            return "webp"
        if sub == b"AVI ":
            return "avi"
        if sub == b"WAVE":
            return "wav"
    if h.startswith(b"BM") and len(h) >= 26 and h[6:10] == b"\x00\x00\x00\x00" and \
            struct.unpack("<I", h[14:18])[0] in (12, 40, 52, 56, 64, 108, 124):
        return "bmp"
    if h.startswith(b"II*\x00") or h.startswith(b"MM\x00*"):
        return "tif"
    if h[:4] == b"FORM" and h[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    if h.startswith(b"\x00\x00\x00\x0cjP  \r\n\x87\n") or h.startswith(b"\xff\x4f\xff\x51"):
        return "jp2"
    if h.startswith(b"8BPS"):
        return "psd"
    if h[:4] in (b"\x00\x00\x01\x00", b"\x00\x00\x02\x00") and len(h) > 6 and 0 < h[4] <= 64 and h[5] == 0:
        return "ico"
    ft = _ftyp(h)
    if ft:
        return ft
    if len(h) >= 8 and h[4:8] in (b"moov", b"mdat", b"wide", b"free") and h[:2] == b"\x00\x00":
        return "mov"
    if h.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm" if b"webm" in h[:64] else "mkv"
    if h.startswith(b"\x30\x26\xb2\x75\x8e\x66\xcf\x11"):
        return "wmv"
    if h.startswith(b"FLV\x01"):
        return "flv"
    if h.startswith(b"\x00\x00\x01\xba") or h.startswith(b"\x00\x00\x01\xb3"):
        return "mpg"
    if h.startswith(b"ID3"):
        return "mp3"
    if h.startswith(b"OggS"):
        return "ogg"
    if h.startswith(b"fLaC"):
        return "flac"
    if h.startswith(b"#!AMR"):
        return "amr"
    if len(h) >= 4 and h[0] == 0xFF and (h[1] & 0xF6) == 0xF0:
        return "aac"
    if len(h) >= 4 and h[0] == 0xFF and (h[1] & 0xE0) == 0xE0 and (h[1] & 0x06) != 0 and (h[2] & 0xF0) != 0xF0:
        return "mp3"
    if h.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    if h.startswith(b"!BDN"):
        return "pst"
    if h.startswith(b"MZ") and len(h) >= 64:
        return "exe"
    if h.startswith(b"\x7fELF"):
        return "elf"
    if h[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"):
        return "macho"
    if h.startswith(b"ElfFile\x00"):
        return "evtx"
    if h.startswith(b"regf"):
        return "regf"
    if h.startswith(b"bplist0"):
        return "plist"
    if h.startswith(b"L\x00\x00\x00\x01\x14\x02\x00"):
        return "lnk"
    if h[:3] in (b"FWS", b"CWS", b"ZWS") and len(h) > 3 and h[3] < 50:
        return "swf"
    if len(h) >= 0x8006 and h[0x8001:0x8006] == b"CD001":
        return "iso"
    return None


_ARCHIVE_SIG_KINDS = {"zip", "7z", "rar", "gz", "bz2", "xz", "zst", "cab", "arj", "lzh", "wim", "tar", "xar",
                      "cpio", "ar", "rpm", "z", "iso"}
_SPLIT_RE = re.compile(r"^(\d{3}|z\d{2}|r\d{2})$")


def _split_part(ext: str, name: str) -> bool:
    """name.001 / name.002 ... (raw split) and name.z01 (spanned zip) parts."""
    return bool(ext and _SPLIT_RE.match(ext) and ext not in ("000",))


def _zip_eocd_only(opener) -> bool:
    if opener is None:
        return False
    try:
        with opener() as f:
            f.seek(0, io.SEEK_END)
            sz = f.tell()
            f.seek(max(0, sz - 66000))
            tail = f.read()
        i = tail.rfind(b"PK\x05\x06")
        # EOCD 'number of this disk' > 0 -> multi-disk archive
        return i >= 0 and len(tail) >= i + 8 and struct.unpack("<H", tail[i + 4:i + 6])[0] > 0
    except Exception:
        return False


def _is_dmg(opener) -> bool:
    if opener is None:
        return False
    try:
        with opener() as f:
            f.seek(0, io.SEEK_END)
            sz = f.tell()
            if sz < 512:
                return False
            f.seek(sz - 512)
            return f.read(4) == b"koly"
    except Exception:
        return False


# ----------------------------------------------------------------- zip / ole

def _zip_names_from_head(head: bytes) -> tuple[list[str], bool]:
    names, enc = [], False
    pos = 0
    while pos + 30 <= len(head) and head[pos:pos + 4] == b"PK\x03\x04" and len(names) < 50:
        flags, = struct.unpack("<H", head[pos + 6:pos + 8])
        csize, = struct.unpack("<I", head[pos + 18:pos + 22])
        nlen, xlen = struct.unpack("<HH", head[pos + 26:pos + 30])
        name = head[pos + 30:pos + 30 + nlen].decode("utf-8", "replace")
        names.append(name)
        if flags & 1:
            enc = True
        if flags & 8:  # data descriptor: sizes unknown in local header
            break
        pos += 30 + nlen + xlen + csize
    return names, enc


def _zip_kind(names: list[str], head: bytes, ext: str) -> str:
    s = set(names)
    if any("com.microsoft.__Messages/" in n or n.startswith("Accounts/") and "com.microsoft.__" in n
           for n in names[:5000]) or (ext == "olm" and not names):
        return "olm"
    if head[30:38] == b"mimetype":
        m = head[38:38 + 80]
        for tag, kind in ((b"opendocument.text", "odt"), (b"opendocument.spreadsheet", "ods"),
                          (b"opendocument.presentation", "odp"), (b"opendocument.graphics", "odg"),
                          (b"application/epub+zip", "epub")):
            if tag in m:
                return kind
    if "[Content_Types].xml" in s or any(n.startswith(("word/", "xl/", "ppt/")) for n in names):
        if "word/document.xml" in s or any(n.startswith("word/") for n in names):
            return "docx"
        if "xl/workbook.xml" in s or any(n.startswith("xl/") for n in names):
            return "xlsx"
        if "ppt/presentation.xml" in s or any(n.startswith("ppt/") for n in names):
            return "pptx"
        if ext in ("docx", "docm", "dotx", "dotm"):
            return "docx"
        if ext in ("xlsx", "xlsm", "xltx", "xltm"):
            return "xlsx"
        if ext in ("pptx", "pptm", "ppsx", "potx"):
            return "pptx"
    if "report.xml" in s and ext == "ufdr":
        return "ufdr"   # Cellebrite UFDR package (content check in _sniff_zip; analyser/extract/parsers/ufdr)
    if "AndroidManifest.xml" in s or "classes.dex" in s:
        return "apk"
    if any(n.startswith("Payload/") and ".app/" in n for n in names):
        return "ipa"
    if "META-INF/MANIFEST.MF" in s and (ext in ("jar", "war", "ear") or any(n.endswith(".class") for n in names)):
        return "jar"
    return "zip"


def _mobile_zip_kind(names: list[str], opener) -> Optional[str]:
    """'clbx' (root 'version' = CLBX-... + metadata*/metadata.msgpack) or 'itunes_zip' (a backup folder inside)."""
    if "version" in names and any(n.startswith("metadata") and n.endswith("/metadata.msgpack") for n in names):
        if opener is None:
            return "clbx"
        try:
            with opener() as f, zipfile.ZipFile(f) as zf, zf.open("version") as r:
                if r.read(5) == b"CLBX-":
                    return "clbx"
        except Exception:  # noqa: BLE001
            pass
    if any(n.lower().endswith("manifest.plist") for n in names):
        from analyser.ingest.logical.itunes_backup import backup_roots
        if backup_roots(names):
            return "itunes_zip"
    if any(n.rsplit("/", 1)[-1].lower() == "info.xml" for n in names) and opener is not None:
        try:   # Huawei HiSuite / KoBackup backup folder zipped (analyser/ingest/logical/huawei_backup.py)
            from analyser.ingest.logical.huawei_backup import backup_roots as hw_roots, is_info_xml
            roots = hw_roots(names)
            if roots:
                with opener() as f, zipfile.ZipFile(f) as zf:
                    for r in roots[:8]:
                        with zf.open(r + "info.xml") as fh:
                            if is_info_xml(fh.read(65536)):
                                return "huawei_zip"
        except Exception:  # noqa: BLE001
            pass
    return None


def _sniff_zip(head: bytes, ext: str, opener) -> TypeInfo:
    names, enc = _zip_names_from_head(head)
    full = False
    if opener is not None:
        try:
            with opener() as f:
                with zipfile.ZipFile(f) as zf:
                    infos = zf.infolist()
                    names = [i.filename for i in infos[:200000]]
                    enc = any(i.flag_bits & 1 for i in infos)
                    full = True
        except Exception:
            pass
    kind = _zip_kind(names, head, ext)
    if kind == "zip" and "report.xml" in names:   # renamed UFDR: report.xml with the Cellebrite namespace
        from .parsers.ufdr import zip_is_ufdr
        if zip_is_ufdr(names, opener, ext):
            kind = "ufdr"
    if kind == "zip":   # mobile extraction ZIPs (analyser/ingest/logical/clbx.py, itunes_backup.py)
        from analyser.ingest.logical.oxygen import oxygen_zip_kind   # Oxygen .ofb/.ofbx/.ofbr (before iTunes)
        kind = oxygen_zip_kind(names, ext, opener) or _mobile_zip_kind(names, opener) or kind
    if kind in ("zip", "xlsx", "docx", "pptx", "odt", "ods", "odp", "odg", "epub"):
        fk = _formats.zip_kind(names, head, ext, opener)
        if fk:
            kind = fk
    if not full and kind == "zip" and ext in ("odt", "ods", "odp", "epub", "jar", "apk", "xps", "vsdx", "idml",
                                               "pages", "numbers", "key", "hwpx", "xlsb", "odb"):
        kind = ext if ext in TYPES else kind
    ti = _mk(kind, ext, encrypted=enc)
    if kind in ("docx", "xlsx", "pptx") and any("/embeddings/" in n for n in names):
        ti.container = "office"
    return ti


def _sniff_ole(ext: str, head: bytes, opener) -> TypeInfo:
    streams: list[str] = []
    ole = None
    try:
        import olefile
        if opener is not None:
            fh = opener()
            try:
                ole = olefile.OleFileIO(fh)
                streams = ["/".join(p) for p in ole.listdir(streams=True, storages=True)]
                top = {s.split("/")[0] for s in streams}
                return _ole_kind(ole, top, ext)
            finally:
                try:
                    ole.close()
                except Exception:
                    pass
                fh.close()
        ole = olefile.OleFileIO(head)
        streams = ["/".join(p) for p in ole.listdir(streams=True, storages=True)]
    except Exception:
        ole = None
        streams = []
    if not streams:
        # heuristic: stream names in UTF-16 inside the head
        def u(s):
            return s.encode("utf-16-le")
        if u("EncryptedPackage") in head:
            return _mk("ooxml-enc", ext, encrypted=True)
        if u("__substg1.0_") in head:
            return _mk("msg", ext)
        if u("WordDocument") in head:
            return _mk("doc", ext)
        if u("Workbook") in head or u("Book") in head:
            return _mk("xls", ext)
        if u("PowerPoint Document") in head:
            return _mk("ppt", ext)
        k = EXT_KIND.get(ext)
        return _mk(k if k in OLE_FAMILY else "ole", ext)
    top = {s.split("/")[0] for s in streams}
    try:
        return _ole_kind(ole, top, ext)
    finally:
        try:
            ole.close()
        except Exception:
            pass


def _ole_kind(ole, top: set, ext: str) -> TypeInfo:
    if True:
        if "EncryptedPackage" in top:
            return _mk("ooxml-enc", ext, encrypted=True)
        if any(s.startswith("__substg1.0_") for s in top) or "__properties_version1.0" in top:
            return _mk("msg", ext)
        if "WordDocument" in top:
            enc = False
            try:
                fib = ole.openstream("WordDocument").read(16)
                enc = bool(struct.unpack("<H", fib[0x0A:0x0C])[0] & 0x0100)
            except Exception:
                pass
            if enc:
                return _mk("ooxml-enc", ext, encrypted=True)
            ti = _mk("doc", ext)
            if "ObjectPool" in top:
                ti.container = "office"
            return ti
        if "Workbook" in top or "Book" in top:
            enc = False
            try:
                wb = ole.openstream("Workbook" if "Workbook" in top else "Book").read(4096)
                pos, n = 0, 0
                while pos + 4 <= len(wb) and n < 40:
                    rt, ln = struct.unpack("<HH", wb[pos:pos + 4])
                    if rt == 0x002F:
                        enc = True
                        break
                    pos += 4 + ln
                    n += 1
            except Exception:
                pass
            if enc:
                return _mk("ooxml-enc", ext, encrypted=True)
            ti = _mk("xls", ext)
            if any(t.startswith("MBD") for t in top):
                ti.container = "office"
            return ti
        if "PowerPoint Document" in top:
            if "EncryptedSummary" in top:
                return _mk("ooxml-enc", ext, encrypted=True)
            ti = _mk("ppt", ext)
            ti.container = "office"
            return ti
        try:
            paths = ["/".join(p) for p in ole.listdir(streams=True, storages=True)]
        except Exception:  # noqa: BLE001
            paths = list(top)
        fk = _formats.ole_kind(top, paths, ext)
        if fk:
            return _mk(fk, ext, encrypted=(fk == "ooxml-enc"))
        k = EXT_KIND.get(ext)
        return _mk(k if k in ("doc", "xls", "ppt", "msg") else "ole", ext)


def _rar_encrypted(head: bytes) -> bool:
    try:
        if head.startswith(b"Rar!\x1a\x07\x00"):
            pos = 7
            for _ in range(4):
                if pos + 7 > len(head):
                    break
                _crc, typ, flags, size = struct.unpack("<HBHH", head[pos:pos + 7])
                if typ == 0x73 and flags & 0x0080:
                    return True
                if typ == 0x74:
                    return bool(flags & 0x0004)
                add = 0
                if flags & 0x8000 and typ != 0x73:
                    add = struct.unpack("<I", head[pos + 7:pos + 11])[0]
                pos += size + add
        elif head.startswith(b"Rar!\x1a\x07\x01\x00"):
            pos = 8 + 4
            size, n = _vint(head, pos)
            typ, _ = _vint(head, n)
            return typ == 4
    except Exception:
        pass
    return False


def _vint(b: bytes, pos: int) -> tuple[int, int]:
    val, shift = 0, 0
    while pos < len(b):
        c = b[pos]
        pos += 1
        val |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            break
    return val, pos


def _7z_encrypted(opener) -> bool:
    if opener is None:
        return False
    try:
        import py7zr
        with opener() as f:
            with py7zr.SevenZipFile(f, mode="r") as z:
                return bool(z.needs_password())
    except Exception as e:  # header-encrypted archives fail to open without a password
        return "password" in str(e).lower() or type(e).__name__ in ("PasswordRequired",)


def _pdf_encrypted(head: bytes, opener) -> bool:
    if b"/Encrypt" in head:
        return True
    if opener is None:
        return False
    try:
        with opener() as f:
            f.seek(0, io.SEEK_END)
            sz = f.tell()
            f.seek(max(0, sz - 65536))
            tail = f.read()
        return b"/Encrypt" in tail
    except Exception:
        return False


# ----------------------------------------------------------------- text kinds

WA_LINE = re.compile(
    r"^[\u200e\u200f\ufeff]?\[?(\d{1,4}[./-]\d{1,2}[./-]\d{1,4}),?\s+(\d{1,2}[:.]\d{2}(?:[:.]\d{2})?)"
    r"(?:[\s\u202f\u00a0]*([AaPp]\.?\s?[Mm]\.?))?\]?\s*(?:[-\u2013~]\s*)?(.*)$")
_HDR = re.compile(r"^([A-Za-z][A-Za-z0-9-]{1,40}):[ \t]?(.*)$")
_MAIL_HDRS = {"from", "to", "cc", "subject", "date", "message-id", "received", "return-path", "mime-version",
              "content-type", "reply-to", "delivered-to", "x-mailer", "in-reply-to", "references", "sender",
              "dkim-signature", "authentication-results", "x-originating-ip", "thread-topic", "x-gm-thrid"}
_LOGLINE = re.compile(
    r"^\s*[\[(]?(?:\d{4}[-/.]\d{2}[-/.]\d{2}[ T]\d{2}:\d{2}|\d{2}[-/.]\d{2}[-/.]\d{2,4}[ T,]+\d{2}:\d{2}|"
    r"[A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}:\d{2}|\d{10}(?:\.\d+)?\s|\d{2}:\d{2}:\d{2}[.,]\d+)")


def _is_whatsapp(lines: list[str]) -> bool:
    hits = 0
    for ln in lines[:40]:
        m = WA_LINE.match(ln)
        if m:
            rest = m.group(4)
            if ": " in rest[:80] or "end-to-end encrypted" in rest or "<Media omitted>" in rest:
                hits += 1
    return hits >= 2 or (hits >= 1 and len([x for x in lines[:40] if x.strip()]) <= 2)


def _headers_score(lines: list[str]) -> int:
    known = 0
    for ln in lines[:60]:
        if ln == "":
            break
        if ln[:1] in (" ", "\t"):
            continue
        m = _HDR.match(ln)
        if not m:
            return 0
        if m.group(1).lower() in _MAIL_HDRS:
            known += 1
    return known


def _csv_delim(lines: list[str], strict: bool) -> Optional[str]:
    rows = [ln for ln in lines[:20] if ln.strip()]
    if len(rows) < 2:
        return None
    if len(rows) > 3:
        rows = rows[:-1]  # last line may be truncated
    for d in ("\t", ",", ";", "|"):
        counts = [r.count(d) for r in rows]
        if counts[0] >= (2 if strict else 1) and all(c == counts[0] for c in counts):
            return d
    return None


_EMLX_HEAD = re.compile(r"^\s*\d{1,12}[ \t]*\r?\n")


def _text_kind(text: str, ext: str, name: str) -> str:
    s = text.lstrip("\ufeff\u200e \t\r\n")
    low = s[:4096].lower()
    lines = s[:65536].splitlines()
    if s.startswith("// <!-- <mdb:mork") or (ext == "msf" and "<mdb:mork" in low[:200]):
        return "msf"
    m = _EMLX_HEAD.match(text)
    if m and _headers_score(text[m.end():m.end() + 65536].splitlines()) >= 2:
        return "eml"  # Apple Mail .emlx: byte count line + RFC 822 message
    if s.startswith("{\\rtf"):
        return "rtf"
    if low.startswith("begin:vcard"):
        return "vcf"
    if low.startswith("begin:vcalendar"):
        return "ics"
    if s.startswith("From ") and lines and len(lines) > 1 and _headers_score(lines[1:]) >= 2:
        return "mbox"
    hs = _headers_score(lines)
    if hs >= 2 and ("from:" in low or "subject:" in low or "received:" in low or "mime-version:" in low):
        if ext in ("mht", "mhtml") or ("multipart/related" in low and "content-location" in low and
                                        "subject:" not in low[:600]):
            return "mht"
        return "eml"
    if low.startswith("<!doctype html") or low.startswith("<html") or re.search(r"<html[\s>]", low[:1024]) \
            or (ext in ("htm", "html", "xhtml") and "<" in low[:200]):
        return "html"
    if low.startswith("<?xml") or (s.startswith("<") and re.match(r"<[A-Za-z_][\w:.-]*[\s>/]", s)):
        if "<svg" in low[:2048]:
            return "svg"
        if "<html" in low[:2048]:
            return "html"
        return "xml"
    if s[:1] == "[" and _is_whatsapp(lines):
        return "whatsapp"
    if s[:1] in ("{", "["):
        if re.match(r'[\[{]\s*("[^"\n]{0,200}"\s*:|[\[{"\d\-tfn\]}])', s[:300]):
            return "json"
    if _is_whatsapp(lines):
        return "whatsapp"
    if ext in ("csv", "tsv", "tab", "psv") or _csv_delim(lines, strict=True):
        if _csv_delim(lines, strict=False) or ext in ("csv", "tsv"):
            return "csv"
    if ext == "log":
        return "log"
    body = [ln for ln in lines[:30] if ln.strip()]
    if len(body) >= 4 and sum(1 for ln in body if _LOGLINE.match(ln)) >= 0.6 * len(body):
        return "log"
    return "txt"


def _rtf_has_objects(opener) -> bool:
    try:
        with opener() as f:
            while True:
                b = f.read(4 * 1024 * 1024)
                if not b:
                    return False
                if b"\\objdata" in b or b"\\objemb" in b:
                    return True
    except Exception:  # noqa: BLE001
        return False


TELEGRAM_KEYS = (b'"personal_information"', b'"frequent_contacts"', b'"left_chats"')


def _json_refine(head: bytes, name: str) -> Optional[str]:
    if any(k in head for k in TELEGRAM_KEYS) or (
            b'"messages"' in head and (b'"from_id"' in head or b'"personal_chat"' in head or
                                       b'"private_group"' in head or b'"date_unixtime"' in head)):
        return "telegram"
    return None


_BROWSER_MARKERS = (b"moz_places", b"keyword_search_terms", b"CREATE TABLE urls", b"CREATE TABLE \"urls\"",
                    b"downloads_url_chains")
_CHAT_DB_MARKERS = (b"key_remote_jid", b"chat_message_join", b"CREATE TABLE sms", b"message_thread",
                    b"jid_row_id", b"CREATE TABLE \"sms\"", b"ZWAMESSAGE")


def _sqlite_category(head: bytes) -> str:
    if any(m in head for m in _BROWSER_MARKERS):
        return "Web History"
    if any(m in head for m in _CHAT_DB_MARKERS):
        return "Chat"
    return "Database"


# ----------------------------------------------------------------- main

try:  # mail-format detection (owned by the mail agent); consulted first, keeps priority
    from .sniff_mail import sniff_mail as _sniff_mail
except Exception:  # noqa: BLE001
    _sniff_mail = None


def _mobile_descriptor_kind(head: bytes, name: str, kind: Optional[str], opener) -> Optional[str]:
    """Cellebrite .ufd / .ufdx descriptors and the Manifest.plist of an iTunes / Finder backup folder."""
    base = os.path.basename((name or "").replace("\\", "/")).lower()
    if base == "manifest.plist" and (kind == "plist" or (kind is None and b"<plist" in head[:4096])):
        data = head
        if opener is not None:
            try:
                with opener() as f:
                    data = f.read(64 * 1024 * 1024)
            except Exception:  # noqa: BLE001
                data = head
        from analyser.ingest.logical.itunes_backup import is_manifest_plist
        if is_manifest_plist(data):
            return "itunes_manifest"
        return None
    if base == "info.xml" and kind is None:   # Huawei HiSuite / KoBackup backup descriptor
        from analyser.ingest.logical.huawei_backup import is_info_xml
        if is_info_xml(head):
            return "huawei_info"
    if kind is not None or len(head) < 8:
        return None
    s = head[:4].lstrip(b"\xef\xbb\xbf\xff\xfe\x00 \t\r\n")
    if s[:1] == b"[" or (head[:2] in (b"\xff\xfe", b"\xfe\xff") and b"[\x00" in head[:8]) or (head[:2] == b"[\x00"):
        from analyser.ingest.logical.ufd import is_ufd_head
        if is_ufd_head(head):
            return "ufd"
    if b"EvidenceCollection" in head[:4096] or b"E\x00v\x00i\x00d\x00e\x00n\x00c\x00e\x00" in head[:8192]:
        from analyser.ingest.logical.ufd import is_ufdx_head
        if is_ufdx_head(head):
            return "ufdx"
    return None


def sniff(head: bytes, name: str, opener: Optional[Callable[[], BinaryIO]] = None) -> TypeInfo:
    ext = _ext_of(name or "")
    if _sniff_mail is not None and head:
        try:
            ti = _sniff_mail(head or b"", name or "", opener)
            if ti is not None:
                return ti
        except Exception:  # noqa: BLE001
            pass
    try:
        return _media_post(_vendor_post(_sniff(head or b"", ext, name or "", opener), head or b"", name or "", opener),
                           head or b"", name or "", opener)
    except Exception:
        k = EXT_KIND.get(ext)
        if k and k in TYPES:
            return _mk(k, ext)
        return TypeInfo()


def _media_post(ti: TypeInfo, head: bytes, name: str, opener) -> TypeInfo:
    """Media artifacts (analyser/extract/parsers/media_artifacts): thumbnail caches, browser-cache entries and Motion
    Photos become containers whose derived objects (thumbnails, cached bodies, embedded videos) are child items."""
    if not head or ti.container is not None and ti.container != "ole":
        return ti
    try:
        from .parsers.media_artifacts import sniff_hint
        k = sniff_hint(ti, head, name, opener)
        if k:
            ti.container = k
    except Exception:  # noqa: BLE001 - sniff never raises
        pass
    return ti


def _vendor_post(ti: TypeInfo, head: bytes, name: str, opener) -> TypeInfo:
    """Vendor mobile outputs (analyser/ingest/logical/vendor_dumps.py, vendor_guide.py): keychain exports become
    kind 'keychain' (credential artifacts, not text-indexed); vendor containers this tool cannot read keep their
    type but get container 'vendor_guide' (status 'unsupported' + export guidance at processing)."""
    if not head or ti.container is not None:
        return ti
    try:
        from analyser.ingest.logical.vendor_dumps import is_keychain_name, keychain_sniff
        if is_keychain_name(name) and keychain_sniff(head, name, opener):
            ti.container = "keychain"
            ti.category = "Data File"
            return ti
        from analyser.ingest.logical.vendor_guide import sniff_hint
        if sniff_hint(head, name):
            ti.container = "vendor_guide"
    except Exception:  # noqa: BLE001 - sniff never raises
        pass
    return ti


def _sniff(head: bytes, ext: str, name: str, opener) -> TypeInfo:
    if not head:
        k = EXT_KIND.get(ext)
        ti = _mk(k, ext) if k in TYPES else TypeInfo()
        ti.mime = "application/x-empty"
        ti.container = None
        return ti

    kind = _binary_kind(head)
    from analyser.ingest.logical.split_tar import is_tar_split_name
    if is_tar_split_name(name):   # name.tar.0 / .tar.1 / .tar.001: parts of one TAR stream (logical/split_tar.py)
        return _mk("split", ext)
    split = _split_part(ext, name)
    if split and (kind in _ARCHIVE_SIG_KINDS or (kind is None and looks_binary(head))):
        if not (kind == "rar" and ext[:1] in ("r", "s")):  # old-style RAR volumes are handled by RAR
            ti = _mk("split", ext)
            return ti
    if kind is None and ext in ("dmg", "smi", "img") and _is_dmg(opener):
        kind = "dmg"
    if kind is None and ext == "zip" and _zip_eocd_only(opener):
        return _mk("split", ext)  # last segment of a spanned zip (name.z01, name.z02, ..., name.zip)
    if kind is None or kind in ("mp3", "aac"):
        fk = _formats.magic_kind(head, ext)
        if fk:
            ti = _mk(fk, ext)
            ti.ext_mismatch = _mismatch(fk, ext)
            return ti
    if kind is None and ext in ("ofb", "ofbx", "ofbr") and looks_binary(head):
        ti = _mk("ofb", ext)   # non-ZIP Oxygen backup: the expander identifies it (encrypted / unknown form)
        from analyser.ingest.logical.oxygen import identify_blob
        ti.encrypted = identify_blob(head)["encrypted_guess"]
        return ti
    mk = _mobile_descriptor_kind(head, name, kind, opener)
    if mk:
        ti = _mk(mk, ext)
        ti.ext_mismatch = _mismatch(mk, ext)
        return ti
    if kind == "plist" and (ext == "webarchive" or b"WebMainResource" in head[:65536]):
        ti = _mk("webarchive", ext)
        ti.ext_mismatch = _mismatch("webarchive", ext)
        return ti
    if kind:
        if kind == "zip":
            ti = _sniff_zip(head, ext, opener)
        elif kind == "ole":
            ti = _sniff_ole(ext, head, opener)
        elif kind == "pdf":
            ti = _mk("pdf", ext, encrypted=_pdf_encrypted(head, opener))
        elif kind == "rar":
            ti = _mk("rar", ext, encrypted=_rar_encrypted(head))
        elif kind == "7z":
            ti = _mk("7z", ext, encrypted=_7z_encrypted(opener))
        elif kind == "ad1":
            ti = _mk("ad1", ext, encrypted=head.startswith(b"ADCRYPT\x00"))
        elif kind == "sqlite":
            ti = _mk("sqlite", ext)
            ti.category = _sqlite_category(head)
        elif kind == "gz" and ext in ("tgz",):
            ti = _mk("gz", ext)
        else:
            ti = _mk(kind, ext)
        kind_for_mm = ti.ext if ti.ext in TYPES else ("ooxml-enc" if ti.category == "Encrypted" else kind)
        ti.ext_mismatch = _mismatch(kind_for_mm, ext)
        return ti

    if looks_binary(head):
        k = EXT_KIND.get(ext)
        ti = TypeInfo(mime="application/octet-stream", category="Unknown", ext="")
        if k in ("mp3", "aac", "mpg", "ts"):
            ti = _mk(k, ext)
        return ti

    text, _enc = decode_bytes(head[:65536], final=False)
    kind = _text_kind(text, ext, name)
    fk = _formats.text_kind(head if not head[:2] in (b"\xff\xfe", b"\xfe\xff") else text.encode("utf-8"), ext, kind)
    if fk:
        ti = _mk(fk, ext)
        ti.ext_mismatch = _mismatch(fk, ext)
        return ti
    if kind == "rtf":
        ti = _mk("rtf", ext)
        ti.ext_mismatch = _mismatch("rtf", ext)
        if opener is not None and _rtf_has_objects(opener):
            ti.container = "office"
        return ti
    if kind == "whatsapp":
        ti = _mk("txt", ext)
        ti.category = "Chat"
        ti.ext_mismatch = _mismatch("txt", ext)
        return ti
    if kind == "json":
        ti = _mk("json", ext)
        if _json_refine(head, name) == "telegram":
            ti.category = "Chat"
        ti.ext_mismatch = _mismatch("json", ext)
        return ti
    if kind == "csv" and ext in ("tsv", "tab"):
        ti = _mk("csv", ext)
        ti.mime = "text/tab-separated-values"
        ti.ext = "tsv"
        return ti
    ti = _mk(kind, ext)
    ti.ext_mismatch = _mismatch(kind, ext)
    return ti
