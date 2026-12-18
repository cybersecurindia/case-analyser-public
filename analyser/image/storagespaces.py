"""Windows Storage Spaces: DETECTION of pool member disks (best effort; virtual disks are not reconstructed).

A disk that belongs to a Storage Spaces pool carries a GPT partition of type
``e75caf8f-f680-4cee-afa3-b001e56efc2d`` ("Storage Spaces") whose start holds the pool database (header
signature ``SPACEDB``, records ``SDBC`` / ``SDBB``). The space-to-disk slab mapping (256 MiB slabs, simple /
mirror / parity resiliency) is not publicly documented; we do not guess it. Instead the pool member is reported
clearly so the examiner knows that (a) the partition is not empty / unrecognised but a pool member and (b) the
virtual disk must be obtained by imaging the mounted space on a live Windows system, or with a specialised tool.

What is reported: the partition, the database signature offset, the pool / disk GUIDs and names found in the
header where readable (UTF-16 strings), and the number of SDBC records seen. Documented in
docs/validation/volume-systems.md.
"""
from __future__ import annotations

import re
import uuid as _uuid

GPT_TYPE = "e75caf8f-f680-4cee-afa3-b001e56efc2d"
SCAN = 2 << 20


def probe(src, gpt_type: str | None = None) -> dict | None:
    """Storage Spaces pool-member report for a partition source, or None."""
    try:
        typed = (gpt_type or "").lower() == GPT_TYPE
        head = src.read_at(0, min(SCAN if typed else 65536, src.size))
    except Exception:  # noqa: BLE001
        return None
    pos = head.find(b"SPACEDB")
    if pos < 0 and (gpt_type or "").lower() != GPT_TYPE:
        return None
    info: dict = {"type": "storage_spaces", "detected_by": [], "reconstructed": False,
                  "note": "Storage Spaces pool member: the virtual disk (space) layout is not publicly documented "
                          "and is not reconstructed. Image the mounted space on the live system or use a "
                          "specialised tool; this partition's content is pool data, not a file system."}
    if (gpt_type or "").lower() == GPT_TYPE:
        info["detected_by"].append("GPT partition type (Storage Spaces)")
    if pos >= 0:
        info["detected_by"].append(f"SPACEDB signature at partition offset {pos}")
        info["spacedb_offset"] = pos
        hdr = head[pos:pos + 0x1000]
        guids = []
        for off in range(8, 0x100, 8):           # GUIDs in the header: report non-zero 16-byte runs as candidates
            g = hdr[off:off + 16]
            if len(g) == 16 and any(g) and g.count(0) < 8 and len(guids) < 4:
                guids.append({"offset": off, "guid_le": str(_uuid.UUID(bytes_le=bytes(g)))})
        info["header_guid_candidates"] = guids
        info["sdbc_records"] = head.count(b"SDBC")
        info["sdbb_records"] = head.count(b"SDBB")
        names = sorted({m.group(0).decode("utf-16-le") for m in re.finditer(rb"(?:[\x20-\x7e]\x00){4,64}",
                                                                              head[pos:pos + 0x100000])})[:20]
        info["utf16_strings"] = names
    return info
