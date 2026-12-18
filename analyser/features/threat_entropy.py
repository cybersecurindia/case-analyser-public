"""Entropy scan and PE quick facts (docs/validation/threat.md).

* Shannon entropy (bits per byte, 0..8) of an item's content (the whole content up to ``max_bytes``; larger items
  use evenly spaced 1 MiB samples - recorded as ``sampled``). An item is FLAGGED when entropy >= threshold
  (default 7.5), size >= ``min_size`` (default 4 KiB) and it is NOT a recognised compressed / encrypted / media
  format (by detected MIME type, extension and leading magic bytes) - i.e. high-entropy content with no format that
  explains it: possible encrypted container (VeraCrypt / TrueCrypt volumes have no header signature), packed or
  encrypted payload, or random data. A heuristic lead, not a finding.
* PE quick facts for Windows executables (``MZ`` + ``PE\\0\\0``): machine, compile timestamp (as written by the
  linker; trivially forged), DLL / subsystem, whether an Authenticode signature blob is PRESENT (the certificate
  table directory - presence only, the signature is not validated), section names with entropy (packed-section
  hint), and the import hash (imphash) when ``pefile`` (MIT) is installed. Parsed natively, bounded.
"""
from __future__ import annotations

import math
import struct

THRESHOLD = 7.5
MIN_SIZE = 4096
MAX_BYTES = 64 * 1024 * 1024
SAMPLE = 1024 * 1024
SAMPLES = 16
PE_MAX = 64 * 1024 * 1024

#: MIME prefixes / exact types whose content is expected to be high-entropy.
_MIME_PREFIX = ("image/", "audio/", "video/", "font/")
_MIME = {
    "application/zip", "application/x-zip-compressed", "application/gzip", "application/x-gzip",
    "application/x-7z-compressed", "application/x-rar", "application/x-rar-compressed", "application/vnd.rar",
    "application/x-bzip2", "application/x-xz", "application/zstd", "application/x-lzma", "application/x-lzip",
    "application/x-compress", "application/x-lz4", "application/x-tar", "application/java-archive",
    "application/vnd.android.package-archive", "application/x-ms-cab-compressed", "application/vnd.ms-cab-compressed",
    "application/x-cab", "application/pdf", "application/x-apple-diskimage", "application/x-iso9660-image",
    "application/epub+zip", "application/x-msi", "application/x-ole-storage", "application/pgp-encrypted",
    "application/pkcs7-mime", "application/x-pkcs12", "application/pkcs8", "application/x-x509-ca-cert",
    "application/x-shockwave-flash", "application/ogg", "application/x-sqlite3", "application/vnd.sqlite3",
}
_MIME_SUB = ("openxmlformats", "opendocument", "vnd.ms-", "zip", "compressed", "encrypted", "x-apple", "itunes")
_EXT = {
    "zip", "gz", "tgz", "7z", "rar", "bz2", "xz", "zst", "lz", "lz4", "lzma", "cab", "jar", "apk", "aab", "ipa",
    "xapk", "msi", "msix", "appx", "docx", "xlsx", "pptx", "odt", "ods", "odp", "epub", "pdf", "jpg", "jpeg", "png",
    "gif", "webp", "heic", "heif", "avif", "jxl", "mp3", "m4a", "aac", "ogg", "opus", "flac", "wma", "mp4", "m4v",
    "mov", "mkv", "webm", "avi", "wmv", "3gp", "flv", "woff", "woff2", "pack", "pak", "dmg", "iso", "wim", "esd",
    "swf", "crx", "xpi", "nupkg", "whl", "pfx", "p12", "gpg", "pgp", "asc", "enc", "aes", "kdbx", "hc", "tc",
    "vhdx", "vmdk", "dat", "db-wal", "pyc", "cache", "idx", "car", "realm",
}
_MAGIC = (b"PK\x03\x04", b"\x1f\x8b", b"7z\xbc\xaf\x27\x1c", b"Rar!", b"BZh", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd",
          b"MSCF", b"%PDF", b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"RIFF", b"OggS", b"fLaC", b"ID3", b"\x1aE\xdf\xa3",
          b"\x00\x00\x00\x18ftyp", b"\x00\x00\x00\x1cftyp", b"\x00\x00\x00\x20ftyp", b"\x00\x00\x00\x14ftyp",
          b"wOFF", b"wOF2", b"\xd0\xcf\x11\xe0", b"-----BEGIN", b"SQLite format 3")


def entropy(data: bytes) -> float:
    if not data:
        return 0.0
    # bytes.count per value (256 C-level passes) is much faster in CPython than a Python loop for large buffers
    counts = [data.count(bytes((i,))) for i in range(256)] if len(data) > 4096 else _small_counts(data)
    n = len(data)
    return -sum((c / n) * math.log2(c / n) for c in counts if c) or 0.0


def _small_counts(data: bytes) -> list[int]:
    c = [0] * 256
    for b in data:
        c[b] += 1
    return c


def known_compressed(mime: str | None, ext: str | None, head: bytes) -> str | None:
    """Reason string when the format explains high entropy, else None."""
    m = (mime or "").lower()
    if m.startswith(_MIME_PREFIX) or m in _MIME or any(s in m for s in _MIME_SUB):
        return f"format {m}"
    e = (ext or "").lower()
    if e in _EXT:
        return f"extension .{e}"
    for sig in _MAGIC:
        if head.startswith(sig):
            return "file signature"
    if len(head) > 8 and head[4:8] == b"ftyp":
        return "file signature (ISO media)"
    return None


def sampled_ranges(size: int, max_bytes: int = MAX_BYTES) -> list[tuple[int, int]]:
    if size <= max_bytes:
        return [(0, size)]
    step = (size - SAMPLE) // (SAMPLES - 1)
    return [(i * step, i * step + SAMPLE) for i in range(SAMPLES)]


# ================================================================================================ PE
MACHINES = {0x14c: "x86", 0x8664: "x64", 0x1c0: "ARM", 0xaa64: "ARM64", 0x1c4: "ARMv7 (Thumb-2)", 0x200: "IA-64"}
SUBSYSTEMS = {1: "native", 2: "Windows GUI", 3: "Windows console", 9: "Windows CE", 10: "EFI application",
              11: "EFI boot driver", 12: "EFI runtime driver", 14: "Xbox", 16: "Windows boot application"}


def is_pe(head: bytes) -> bool:
    if len(head) < 0x40 or head[:2] != b"MZ":
        return False
    off = struct.unpack_from("<I", head, 0x3C)[0]
    return off + 4 <= len(head) and head[off:off + 4] == b"PE\x00\x00"


def pe_facts(data: bytes) -> dict | None:
    """Native PE header facts; adds imphash via pefile when installed. None when not a PE."""
    if not is_pe(data[:4096] if len(data) >= 4096 else data):
        return None
    try:
        off = struct.unpack_from("<I", data, 0x3C)[0]
        coff = off + 4
        machine, nsec, ts, _, _, optsize, chars = struct.unpack_from("<HHIIIHH", data, coff)
        opt = coff + 20
        magic = struct.unpack_from("<H", data, opt)[0]
        pe32p = magic == 0x20B
        subsystem = struct.unpack_from("<H", data, opt + 68)[0]
        dd = opt + (112 if pe32p else 96)
        ndirs = struct.unpack_from("<I", data, dd - 4)[0]
        sec_dir = struct.unpack_from("<II", data, dd + 8 * 4) if ndirs > 4 else (0, 0)
        clr_dir = struct.unpack_from("<II", data, dd + 8 * 14) if ndirs > 14 else (0, 0)
        sections = []
        so = opt + optsize
        for i in range(min(nsec, 96)):
            name, vsize, va, rsize, rptr = struct.unpack_from("<8sIIII", data, so + 40 * i)
            raw = data[rptr:rptr + rsize] if rptr and rsize else b""
            sections.append({"name": name.rstrip(b"\x00").decode("latin-1"), "virtual_size": vsize,
                             "raw_size": rsize, "entropy": round(entropy(raw), 3) if raw else None})
    except struct.error:
        return {"pe": True, "error": "truncated or malformed PE header"}
    out = {"pe": True, "machine": MACHINES.get(machine, hex(machine)), "compile_time": ts or None,
           "compile_time_note": "linker timestamp as written in the file header (can be forged or zeroed; "
                                "reproducible builds write a hash here)",
           "dll": bool(chars & 0x2000), "pe32_plus": pe32p, "subsystem": SUBSYSTEMS.get(subsystem, subsystem),
           "dotnet": bool(clr_dir[0] and clr_dir[1]),
           "signature_present": bool(sec_dir[0] and sec_dir[1]),
           "signature_note": "Authenticode certificate table present - signature not validated" if sec_dir[1]
           else "no Authenticode certificate table (unsigned, or catalog-signed)",
           "sections": sections,
           "packed_hint": any((s["entropy"] or 0) >= 7.2 for s in sections),
           "imphash": None}
    out["imphash"], out["imphash_engine"] = _imphash(data)
    return out


def _imphash(data: bytes) -> tuple[str | None, str | None]:
    try:
        import pefile
    except Exception:  # noqa: BLE001
        return None, "pefile not installed"
    try:
        pe = pefile.PE(data=data, fast_load=True)
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        h = pe.get_imphash() or None
        pe.close()
        return h, f"pefile {getattr(pefile, '__version__', '?')}"
    except Exception as e:  # noqa: BLE001
        return None, f"pefile error: {type(e).__name__}"
