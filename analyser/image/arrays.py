"""Multi-image arrays: several evidence images (e.g. one E01 per RAID member disk) opened as ONE evidence.

An array is described by a small JSON *descriptor* file (``*.caarray``) that the examiner creates (UI: Process >
RAID / multi-disk arrays, API ``/api/cases/{c}/process/arrays``). The descriptor is opened like any other image
(:func:`analyser.image.open_image`), so locators, re-opening in worker processes and resume all work unchanged.
The member images themselves are only ever opened read-only.

Descriptor::

    {"case_analyser_array": 1,
     "name": "Server RAID-5", "kind": "auto" | "md" | "raid" | "lvm" | "ldm",
     "members": [{"image": "D:/ev/disk1.E01", "offset": 1048576, "size": 500105217024, "volume": "p1",
                  "label": "Disk 1"}, {"image": null, "label": "missing disk 3"}, ...],
     "raid": {"level": "5", "chunk": 65536, "layout": "left-symmetric", "start_offset": 0, "near": 2},
     "created": "...", "created_by": "..."}

* ``md``   Linux md: member roles / geometry come from the md superblocks (member order is irrelevant).
* ``raid`` hardware RAID / unknown metadata: the examiner's parameters; ``members`` order = RAID member order,
           ``image: null`` marks a missing member (RAID-5 / 1 / 10 degraded reconstruction).
* ``lvm``  a volume group spanning several PVs; ``ldm``: Windows dynamic disks of one disk group.
* ``auto`` md if every member carries an md superblock of one array, else LVM PVs, else LDM disks.

Media of the array evidence: for md / raid the assembled array device (hashable: the hash is of the reconstructed
array, not of any member); for lvm / ldm the members concatenated (the logical volumes are listed as volumes).
"""
from __future__ import annotations

import json
import os
import re

from .errors import CorruptImageError, UnsupportedImageError
from .raidmap import MappedSource, RaidSource

MAGIC_RE = re.compile(rb'\s*\{\s*"case_analyser_array"')
EXT = ".caarray"


def is_descriptor(head: bytes) -> bool:
    return MAGIC_RE.match(head) is not None


def load(path: str) -> dict:
    with open(path, "rb") as f:
        raw = f.read(4 << 20)
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise CorruptImageError(f"array descriptor {os.path.basename(path)} is not valid JSON: {e}", path=path) from e
    if d.get("case_analyser_array") != 1 or not isinstance(d.get("members"), list) or not d["members"]:
        raise CorruptImageError(f"array descriptor {os.path.basename(path)}: unsupported version or no members",
                                path=path)
    return d


def write(path: str, desc: dict) -> str:
    d = {"case_analyser_array": 1, **{k: v for k, v in desc.items() if k != "case_analyser_array"}}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1, sort_keys=False)
    os.replace(tmp, path)
    return path


class _MemberView:
    def __init__(self, img, offset: int, size: int | None, label: str):
        self.img = img
        self.base = offset
        self.size = max(0, (img.size - offset) if size is None else min(size, img.size - offset))
        self.name = label

    def read_at(self, offset: int, n: int) -> bytes:
        if offset >= self.size or n <= 0:
            return b""
        return self.img.read(self.base + offset, min(n, self.size - offset))


class ArrayBackend:
    format = "array"

    def __init__(self, path: str, passwords=(), keys=()):
        from .container import Image
        self.path = path
        self.desc = load(path)
        base = os.path.dirname(os.path.abspath(path))
        self.images, self.members, self.segments = [], [], [os.path.abspath(path)]
        self.member_info = []
        for k, m in enumerate(self.desc["members"]):
            ip = m.get("image")
            if not ip:
                self.members.append(None)
                self.member_info.append({"slot": k, "missing": True, "label": m.get("label")})
                continue
            p = ip if os.path.isabs(ip) else os.path.join(base, ip)
            img = Image(p, passwords=passwords, bitlocker_keys=keys)
            self.images.append(img)
            self.segments.extend(img.segments)
            label = m.get("label") or os.path.basename(p)
            self.members.append(_MemberView(img, int(m.get("offset") or 0), m.get("size"), label))
            self.member_info.append({"slot": k, "image": p, "format": img.format, "volume": m.get("volume"),
                                     "offset": int(m.get("offset") or 0), "size": self.members[-1].size,
                                     "label": label})
        self.kind = (self.desc.get("kind") or "auto").lower()
        self.report: dict = {}
        self.volume_members: list | None = None      # lvm / ldm: members whose volumes are listed directly
        self.src = self._assemble()
        self.size = self.src.size

    def _assemble(self):
        from . import ldm, lvm, mdraid
        present = [m for m in self.members if m is not None]
        kind = self.kind
        if kind == "auto":
            mds = [mdraid.probe(m) for m in present]
            if mds and all(mds) and len({x.array_uuid for x in mds}) == 1:
                kind = "md"
            elif any(lvm.probe(m) for m in present):
                kind = "lvm"
            elif any(ldm.probe(m) for m in present):
                kind = "ldm"
            else:
                raise UnsupportedImageError(f"array {os.path.basename(self.path)}: the members carry no md / LVM / "
                                            "LDM metadata; choose 'hardware RAID' and enter the parameters",
                                            path=self.path)
        self.kind = kind
        if kind == "md":
            mem = []
            for m in present:
                p = mdraid.probe(m)
                if p is None:
                    raise CorruptImageError(f"array member {m.name} has no md superblock", path=self.path)
                mem.append(p)
            groups = mdraid.group(mem)
            if len(groups) > 1:
                raise CorruptImageError(f"members belong to {len(groups)} different md arrays: "
                                        + ", ".join(sorted(groups)), path=self.path)
            src, rep = mdraid.assemble(mem, self.desc.get("name") or "")
            if src is None:
                raise UnsupportedImageError(f"md array cannot be assembled: {rep.get('error')}", path=self.path)
            self.report = rep
            return src
        if kind == "raid":
            r = self.desc.get("raid") or {}
            off = int(r.get("start_offset") or 0)
            src = RaidSource(str(r.get("level", "5")), self.members, int(r.get("chunk") or 65536),
                             layout=r.get("layout") or "left-symmetric", offsets=[off] * len(self.members),
                             near=int(r.get("near") or 2), name=self.desc.get("name") or "hardware RAID")
            self.report = {"type": "raid", "parameters": r, **src.describe(),
                           "note": "Reconstructed with examiner-supplied parameters (hardware RAID)."}
            return src
        if kind in ("lvm", "ldm"):
            self.volume_members = present
            self.report = {"type": kind, "members": len(present)}
            return MappedSource([(m.size, m, 0) for m in present], f"{kind} members")
        raise UnsupportedImageError(f"unknown array kind {kind!r}", path=self.path)

    def read(self, offset: int, size: int) -> bytes:
        return self.src.read_at(offset, size)

    def acquisition(self) -> dict:
        members = []
        for info, m in zip(self.member_info, self.members):
            d = dict(info)
            if m is not None:
                try:
                    acq = m.img.acquisition() or {}
                    d["stored_hashes"] = {k: acq.get(k) for k in ("md5", "sha1", "sha256") if acq.get(k)}
                    d["evidence_number"] = acq.get("evidence_number")
                except Exception as e:  # noqa: BLE001
                    d["acquisition_error"] = str(e)
            members.append(d)
        return {"format": "array", "array_kind": self.kind, "array_name": self.desc.get("name"),
                "media_size": self.size, "members": members, "array": self.report,
                "descriptor": os.path.abspath(self.path), "created": self.desc.get("created"),
                "created_by": self.desc.get("created_by"),
                "note": "Virtual evidence assembled from several images; verify each member image separately. "
                        "Hashes of this evidence are of the reconstructed array content."}

    def close(self) -> None:
        for img in self.images:
            try:
                img.close()
            except Exception:  # noqa: BLE001
                pass
