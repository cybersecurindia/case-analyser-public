"""Pure-Python reader for EWF (E01/S01, "EWF-E01"/"EWF-S01" version 1) section chains.

libewf's Python binding does not expose the acquisition read-error list ("error2" section) nor sessions, so
they are read directly from the segment files (read-only). Format reference: libewf documentation
"Expert Witness Compression Format (EWF)" (Joachim Metz). Ex01/Lx01 (EWF2) section layouts are different;
for those the error list is reported as not parsed rather than guessed.
"""
from __future__ import annotations

import os
import struct

_DESC = struct.Struct("<16sQQ40sI")  # type, next offset, size, padding, adler32


def _sections(path: str):
    with open(path, "rb") as f:
        head = f.read(13)
        if not head.startswith(b"EVF\x09\x0d\x0a\xff\x00"):
            return
        f.seek(0, os.SEEK_END)
        fsize = f.tell()
        off = 13
        for _ in range(100000):
            if off + _DESC.size > fsize:
                yield "<truncated>", off, fsize, f
                return
            f.seek(off)
            raw = f.read(_DESC.size)
            typ, nxt, size, _pad, _ck = _DESC.unpack(raw)
            typ = typ.rstrip(b"\0").decode("ascii", "replace")
            yield typ, off, size, f
            if typ in ("next", "done") or nxt <= off:
                return
            off = nxt


def scan(segments: list[str], sector_size: int = 512) -> dict:
    out: dict = {"error_ranges": [], "sessions": []}
    if not segments:
        return out
    with open(segments[0], "rb") as f:
        sig = f.read(8)
    if sig.startswith(b"EVF2"):
        out["ewf_variant"] = "EWF2 (Ex01)"
        out["error_ranges_note"] = "acquisition read-error list of Ex01 images is not parsed by this tool"
        return out
    out["ewf_variant"] = "EWF1 (E01/S01)"
    seen_err = set()
    for seg in segments:
        last = None
        try:
            for typ, off, size, f in _sections(seg):
                last = typ
                body = off + _DESC.size
                if typ == "<truncated>":
                    out.setdefault("integrity_warnings", []).append(
                        f"segment {os.path.basename(seg)} is truncated: its section chain continues at offset {off} "
                        f"but the file is only {size} bytes; data stored after that point cannot be read")
                    continue
                if typ == "error2":
                    f.seek(body)
                    hdr = f.read(520)
                    if len(hdr) < 4:
                        continue
                    (n,) = struct.unpack_from("<I", hdr, 0)
                    n = min(n, 1_000_000)
                    data = f.read(8 * n)
                    for i in range(len(data) // 8):
                        start, count = struct.unpack_from("<II", data, i * 8)
                        if (start, count) in seen_err:
                            continue
                        seen_err.add((start, count))
                        out["error_ranges"].append({"start_sector": start, "sector_count": count,
                                                    "offset": start * sector_size,
                                                    "length": count * sector_size})
                elif typ == "session" and not out["sessions"]:
                    f.seek(body)
                    hdr = f.read(36)
                    if len(hdr) < 4:
                        continue
                    (n,) = struct.unpack_from("<I", hdr, 0)
                    data = f.read(32 * min(n, 10000))
                    for i in range(len(data) // 32):
                        flags, start = struct.unpack_from("<II", data, i * 32)
                        out["sessions"].append({"flags": flags, "start_sector": start})
                elif typ == "digest":
                    f.seek(body)
                    d = f.read(36)
                    if len(d) == 36:
                        sha1 = d[16:36]
                        if any(sha1):
                            out["digest_sha1"] = sha1.hex()
            if last not in ("done", "next", "<truncated>", None):
                out.setdefault("integrity_warnings", []).append(
                    f"segment {os.path.basename(seg)} does not end with a 'done' or 'next' section")
        except OSError as e:  # unreadable segment: report, do not fail opening
            out.setdefault("section_errors", []).append(f"{os.path.basename(seg)}: {e}")
    return out
