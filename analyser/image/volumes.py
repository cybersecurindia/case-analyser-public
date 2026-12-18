"""Volume discovery: MBR (incl. extended/logical), GPT, whole-disk file systems, BitLocker, LUKS, VSS, APFS.
Linux md RAID, LVM2, Windows dynamic disks (LDM), Storage Spaces (detection) and VeraCrypt/TrueCrypt are added
by analyser/image/volsys.py (hooks below: _volsys_disk / _volsys_expand).

Partition tables are parsed in pure Python (MBR: libvsmbr-python has no Linux / py3.13 wheels; GPT is parsed
by the same code for consistent behaviour and is cross-checked against libvsgpt in the tests).
Encrypted volumes use libbde / libluksde; VSS uses libvshadow; APFS containers use libfsapfs.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import struct
import threading
import uuid
from ._io import LibyalFileObject, LibyalSource, RangeSource, Source
from .errors import ImageError

# --------------------------------------------------------------------------- file-system signatures

FS_LABELS = {"ntfs": "NTFS", "fat": "FAT", "exfat": "exFAT", "ext": "ext", "hfs": "HFS+", "apfs": "APFS", "f2fs": "F2FS"}


def detect_fs(src: Source) -> str | None:
    """'ntfs' | 'fat' | 'exfat' | 'ext' | 'hfs' | 'apfs' | 'bitlocker' | 'luks' | None by on-disk signature."""
    try:
        b = src.read_at(0, 4096)
    except ImageError:
        return None
    if len(b) < 512:
        return None
    if b[3:11] == b"-FVE-FS-":
        return "bitlocker"
    if b[0:6] == b"LUKS\xba\xbe":
        return "luks"
    if b[3:11] == b"NTFS    ":
        return "ntfs"
    if b[3:11] == b"EXFAT   ":
        return "exfat"
    if len(b) >= 36 and b[32:36] == b"NXSB":
        return "apfs"
    if len(b) >= 1028 and b[1024:1028] == b"\x10\x20\xf5\xf2":   # F2FS (Android userdata)
        return "f2fs"
    if len(b) >= 1084 and b[1080:1082] == b"\x53\xef":
        return "ext"
    if len(b) >= 1026 and b[1024:1026] in (b"H+", b"HX"):
        return "hfs"
    if _looks_fat(b):
        # BitLocker To Go keeps a FAT-looking boot sector with the FVE signature elsewhere
        if b"MSWIN4.1" in b[3:11] and _bde_signature(src):
            return "bitlocker"
        return "fat"
    return None


def _bde_signature(src: Source) -> bool:
    try:
        import pybde
        return bool(pybde.check_volume_signature_file_object(LibyalFileObject(src)))
    except Exception:  # noqa: BLE001
        return False


def _looks_fat(b: bytes) -> bool:
    if b[0] not in (0xEB, 0xE9):
        return False
    bps = struct.unpack_from("<H", b, 11)[0]
    spc = b[13]
    reserved = struct.unpack_from("<H", b, 14)[0]
    nfats = b[16]
    if bps not in (512, 1024, 2048, 4096) or spc == 0 or spc & (spc - 1) or reserved == 0 or nfats not in (1, 2):
        return False
    return b[54:57] == b"FAT" or b[82:87] == b"FAT32" or b[510:512] == b"\x55\xaa"


# --------------------------------------------------------------------------- partition tables

MBR_TYPES = {0x01: "FAT12", 0x04: "FAT16 <32M", 0x05: "Extended", 0x06: "FAT16", 0x07: "NTFS/exFAT/HPFS",
             0x0B: "FAT32 (CHS)", 0x0C: "FAT32 (LBA)", 0x0E: "FAT16 (LBA)", 0x0F: "Extended (LBA)",
             0x11: "Hidden FAT12", 0x14: "Hidden FAT16", 0x17: "Hidden NTFS", 0x1B: "Hidden FAT32",
             0x1C: "Hidden FAT32 (LBA)", 0x27: "Windows recovery", 0x42: "Windows dynamic (LDM)",
             0x82: "Linux swap", 0x83: "Linux", 0x85: "Linux extended", 0x8E: "Linux LVM", 0xA5: "FreeBSD",
             0xA8: "Apple UFS", 0xAF: "Apple HFS/HFS+", 0xEE: "GPT protective", 0xEF: "EFI system", 0xFD: "Linux RAID"}
GPT_TYPES = {"c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI system", "e3c9e316-0b5c-4db8-817d-f92df00215ae":
             "Microsoft reserved", "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Basic data",
             "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Windows recovery",
             "5808c8aa-7e8f-42e0-85d2-e1e90434cfb3": "LDM metadata", "af9b60a0-1431-4f62-bc68-3311714a69ad": "LDM data",
             "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux filesystem", "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f":
             "Linux swap", "e6d6d379-f507-44c2-a23c-238f2a3df928": "Linux LVM",
             "48465300-0000-11aa-aa11-00306543ecac": "Apple HFS+", "7c3457ef-0000-11aa-aa11-00306543ecac": "Apple APFS",
             "426f6f74-0000-11aa-aa11-00306543ecac": "Apple boot", "ca7d7ccb-63ed-4c53-861c-1742536059cc": "LUKS"}
_EXTENDED = (0x05, 0x0F, 0x85)


class PartitionEntry:
    def __init__(self, index: int, offset: int, size: int, scheme: str, ptype: str, guid: str | None = None,
                 name: str | None = None, extra: dict | None = None):
        self.index, self.offset, self.size, self.scheme = index, offset, size, scheme
        self.ptype, self.guid, self.name, self.extra = ptype, guid, name, extra or {}


def parse_mbr(src: Source, sector: int = 512) -> list[PartitionEntry] | None:
    """Primary + logical partitions, or None if sector 0 is not a plausible MBR."""
    s0 = src.read_at(0, 512)
    if len(s0) < 512 or s0[510:512] != b"\x55\xaa":
        return None
    entries = []
    for i in range(4):
        e = s0[446 + 16 * i: 462 + 16 * i]
        status, ptype = e[0], e[4]
        lba, count = struct.unpack_from("<II", e, 8)
        if status not in (0x00, 0x80):
            return None
        entries.append((i + 1, status, ptype, lba, count))
    if not any(t for _, _, t, _, c in entries if c):
        return None
    out: list[PartitionEntry] = []
    n_logical = 4
    for idx, status, ptype, lba, count in entries:
        if not ptype or not count:
            continue
        if ptype in _EXTENDED:
            # EBR chain. In each EBR every entry is read (not only the first two: DFTT #1 has a hand-made third
            # entry). Data entries are relative to the EBR that holds them; extended (link) entries are relative to
            # the start of the primary extended partition. Several links are followed; loops are guarded.
            ext_base = lba
            todo, seen = [lba], set()
            while todo and len(seen) < 1024:
                ebr = todo.pop(0)
                if ebr in seen:
                    continue
                seen.add(ebr)
                b = src.read_at(ebr * sector, 512)
                if len(b) < 512 or b[510:512] != b"\x55\xaa":
                    continue
                links = []
                for k in range(4):
                    t = b[446 + 16 * k + 4]
                    rel, cnt = struct.unpack_from("<II", b, 446 + 16 * k + 8)
                    if not t or not cnt:
                        continue
                    if t in _EXTENDED:
                        if rel:
                            links.append(ext_base + rel)
                        continue
                    n_logical += 1
                    out.append(PartitionEntry(n_logical, (ebr + rel) * sector, cnt * sector, "mbr", f"0x{t:02x}",
                                              extra={"mbr_type": t, "type_name": MBR_TYPES.get(t, ""),
                                                     "logical": True, "ebr_sector": ebr, "ebr_entry": k}))
                todo.extend(x for x in links if x not in seen)
            continue
        out.append(PartitionEntry(idx, lba * sector, count * sector, "mbr", f"0x{ptype:02x}",
                                  extra={"mbr_type": ptype, "type_name": MBR_TYPES.get(ptype, ""),
                                         "bootable": status == 0x80}))
    return out


def parse_gpt(src: Source) -> list[PartitionEntry] | None:
    for sector in (512, 4096):
        hdr = src.read_at(sector, 92)
        if hdr[:8] != b"EFI PART":
            continue
        entries_lba, n, esize = struct.unpack_from("<QII", hdr, 72)
        if esize < 128 or esize > 4096 or n > 4096:
            return None
        raw = src.read_at(entries_lba * sector, n * esize)
        out = []
        for i in range(len(raw) // esize):
            e = raw[i * esize:(i + 1) * esize]
            if e[:16] == b"\0" * 16:
                continue
            tguid = str(uuid.UUID(bytes_le=e[:16]))
            pguid = str(uuid.UUID(bytes_le=e[16:32]))
            first, last, attrs = struct.unpack_from("<QQQ", e, 32)
            name = e[56:128].decode("utf-16-le", "replace").split("\0")[0]
            if last < first:
                continue
            out.append(PartitionEntry(i + 1, first * sector, (last - first + 1) * sector, "gpt", tguid, pguid, name,
                                      {"type_name": GPT_TYPES.get(tguid, ""), "attributes": attrs}))
        return out
    return None


# --------------------------------------------------------------------------- Volume

_RECOVERY_RE = re.compile(r"^\d{6}(-\d{6}){7}$")


class Volume:
    """A partition / logical volume. ``offset`` is the media byte offset (None for VSS stores and volumes inside
    containers that have no fixed media position). Read decrypted / snapshot content with :meth:`read`."""

    def __init__(self, image, vid: str, source: Source, *, offset: int | None, size: int, scheme: str,
                 ptype: str | None = None, guid: str | None = None, label: str | None = None, index: int = 0,
                 parent: str | None = None):
        self.image = image
        self.id = vid
        self.source = source
        self.offset = offset
        self.size = size
        self.scheme = scheme
        self.type = ptype
        self.guid = guid
        self.label = label
        self.index = index
        self.parent = parent
        self.encrypted: str | None = None
        self.unlocked: bool = True
        self.fs_type: str | None = None
        self.error: str | None = None        # e.g. why a volume is locked / cannot be opened
        self.info: dict = {}                 # scheme/encryption/VSS details (JSON-able)
        self._fs = None
        self._fs_lock = threading.Lock()
        self._keep: list = []               # libyal objects that must outlive the source
        self._apfs = None                   # (container, volume index) for APFS volumes

    # random access to the (decrypted) volume content
    def read(self, offset: int, size: int) -> bytes:
        return self.source.read_at(offset, size)

    def read_at(self, offset: int, size: int) -> bytes:
        return self.source.read_at(offset, size)

    @property
    def display_name(self) -> str:
        fs = FS_LABELS.get(self.fs_type or "", None)
        if self.scheme == "vss":
            d = self.info.get("created_iso", "")[:10]
            inner = " ".join(x for x in (fs, d) if x)
            return f"VSS {self.info.get('store_number', self.id[3:])} ({inner})" if inner else f"VSS {self.id[3:]}"
        what = fs or ({"bitlocker": "BitLocker", "luks": "LUKS", "veracrypt": "VeraCrypt"}.get(
            self.encrypted or "", None)) or self.info.get("container_label") or "Unknown"
        if self.encrypted and not self.unlocked:
            what = f"{what}, locked"
        if self.info.get("display_prefix"):        # md / LVM / LDM volumes (analyser/image/volsys.py)
            return f"{self.info['display_prefix']} ({what})"
        if self.scheme == "none":
            return f"Volume ({what})"
        num = self.id[1:] if self.id.startswith("p") else self.id
        return f"Partition {num} ({what})"

    def open_fs(self):
        """The volume's FileSystem, or None when locked / unrecognised (see ``error``). Cached; thread-safe."""
        with self._fs_lock:
            if self._fs is not None:
                return self._fs
            if self.encrypted and not self.unlocked:
                return None
            if not self.fs_type:
                return None
            from . import filesystems
            self._fs = filesystems.open_filesystem(self)
            return self._fs

    def to_dict(self) -> dict:
        return {"id": self.id, "offset": self.offset, "size": self.size, "scheme": self.scheme, "type": self.type,
                "guid": self.guid, "label": self.label, "encrypted": self.encrypted, "unlocked": self.unlocked,
                "fs_type": self.fs_type, "display_name": self.display_name, "parent": self.parent,
                "error": self.error, "info": self.info}

    def close(self) -> None:
        if self._fs is not None:
            try:
                self._fs.close()
            except Exception:  # noqa: BLE001
                pass
            self._fs = None
        for o in self._keep:
            try:
                o.close()
            except Exception:  # noqa: BLE001
                pass
        self._keep.clear()

    def __repr__(self) -> str:
        return f"<Volume {self.id} {self.display_name} off={self.offset} size={self.size}>"


# --------------------------------------------------------------------------- discovery

def discover_volumes(image, include_vss: bool = False) -> list[Volume]:
    sector = image.sector_size or 512
    vols: list[Volume] = []
    members = getattr(getattr(image, "_b", None), "volume_members", None)
    if members:   # multi-image LVM / LDM array evidence (analyser/image/arrays.py): volumes come from the members
        from . import volsys
        return volsys.array_children(image, members, _setup_volume)
    disk = _volsys_disk(image)       # image, or the plaintext view of an unlocked VeraCrypt system drive
    _discover_in(image, disk, 0, image.size, "", vols, sector, depth=0)
    out: list[Volume] = []
    for v in vols:
        _setup_volume(image, v)
        out.append(v)
        out.extend(getattr(v, "_apfs_extra", []))
        _volsys_expand(image, v)
        out.extend(getattr(v, "_volsys_extra", []))
    vols = out
    if include_vss:
        n = 0
        for v in list(vols):
            if v.fs_type == "ntfs":
                n = _add_vss(image, v, vols, n)
    return vols


def _volsys_disk(image):
    """VeraCrypt/TrueCrypt MBR system encryption hook (analyser/image/volsys.py); never fails discovery."""
    try:
        from . import volsys
        return volsys.disk_source(image)
    except Exception as e:  # noqa: BLE001
        image.volsys_info = {"error": f"{type(e).__name__}: {e}"}
        return image


def _volsys_expand(image, v: Volume) -> None:
    """md RAID / LVM2 / Windows LDM / Storage Spaces / VeraCrypt for a volume without a known file system
    (analyser/image/volsys.py). Child volumes land in ``v._volsys_extra``. Never fails discovery."""
    try:
        from . import volsys
        if (v.fs_type or (v.encrypted and not v.unlocked)) and not volsys.is_ldm_partition(v):
            return
        volsys.expand(image, v, _setup_volume)
    except Exception as e:  # noqa: BLE001
        v.info["volume_system_error"] = f"{type(e).__name__}: {e}"


def _discover_in(image, src: Source, base: int, size: int, prefix: str, vols: list, sector: int, depth: int):
    fs = detect_fs(src)
    parts = None
    if fs is None or fs == "fat":  # a FAT boot sector also ends in 55AA: only treat as MBR if it is not FAT
        parts = parse_gpt(src)
        if parts is None and fs is None:
            parts = parse_mbr(src, sector)
            if parts and any(p.extra.get("mbr_type") == 0xEE for p in parts):
                parts = parse_gpt(src) or parts
    if not parts:
        vid = prefix.rstrip(".") or "p1"
        scheme = "none" if not prefix else "mbr"
        vols.append(Volume(image, vid, src, offset=base, size=size, scheme=scheme, index=len(vols) + 1))
        return
    for p in parts:
        if p.offset >= size:
            continue
        psize = min(p.size, size - p.offset)
        sub = RangeSource(src, p.offset, psize, name=f"partition {prefix}{p.index}")
        vid = f"{prefix}p{p.index}" if not prefix else f"{prefix}{p.index}"
        if depth < 2 and p.scheme == "mbr" and detect_fs(sub) is None and (parse_gpt(sub) or parse_mbr(sub, sector)):
            _discover_in(image, sub, base + p.offset, psize, vid + ".", vols, sector, depth + 1)
            continue
        v = Volume(image, vid, sub, offset=base + p.offset, size=psize, scheme=p.scheme, ptype=p.ptype,
                   guid=p.guid, label=p.name or None, index=p.index)
        v.info.update({k: val for k, val in p.extra.items() if k != "mbr_type"})
        vols.append(v)


def _setup_volume(image, v: Volume) -> None:
    kind = detect_fs(v.source)
    if kind == "bitlocker":
        v.encrypted = "bitlocker"
        _unlock_bde(image, v)
    elif kind == "luks":
        v.encrypted = "luks"
        _unlock_luks(image, v)
    else:
        v.fs_type = kind
    if v.fs_type == "apfs":
        _setup_apfs(image, v)
    if v.fs_type and not v.label:
        v.label = _fs_label(v)


def _keys(image) -> list[str]:
    seen, out = set(), []
    for k in [*image.bitlocker_keys, *image.passwords]:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _unlock_bde(image, v: Volume) -> None:
    try:
        import pybde
    except ImportError:
        v.unlocked = False
        v.error = "BitLocker volume: libbde-python is not installed, the volume cannot be decrypted"
        return
    keys = _keys(image)
    info = {}
    for attempt in [None, *keys]:
        vol = pybde.volume()
        try:
            vol.open_file_object(LibyalFileObject(v.source))
        except (IOError, OSError) as e:
            v.unlocked = False
            v.error = f"BitLocker metadata could not be read: {e}"
            return
        if not info:
            info = _bde_info(vol)
        if attempt is None:
            if not vol.is_locked():  # clear key (suspended protection)
                break
            vol.close()
            continue
        try:
            k = attempt.strip()
            if _RECOVERY_RE.match(k):
                vol.set_recovery_password(k)
            elif k.lower().endswith(".bek") and os.path.isfile(k):
                vol.read_startup_key(k)
            else:
                vol.set_password(k)
            if vol.unlock():
                info["unlocked_with"] = ("recovery password" if _RECOVERY_RE.match(k) else
                                         "startup key" if k.lower().endswith(".bek") else "password")
                break
        except (IOError, OSError):
            pass
        vol.close()
    else:
        v.unlocked = False
        v.info["encryption"] = info
        v.error = (f"BitLocker volume is locked: none of the {len(keys)} supplied key(s) unlocked it"
                   if keys else "BitLocker volume is locked: no recovery key / password / startup key supplied")
        return
    if not vol.is_locked() and "unlocked_with" not in info:
        info["unlocked_with"] = "clear key (protection suspended)"
    v.unlocked = True
    v._keep.append(vol)
    v.source = LibyalSource(vol, vol.get_size(), name=f"BitLocker {v.id}")
    v.info["encryption"] = info
    v.fs_type = detect_fs(v.source)


def _bde_info(vol) -> dict:
    out: dict = {"type": "bitlocker"}

    def grab(key, fn):
        try:
            out[key] = fn()
        except Exception:  # noqa: BLE001 - some fields are unavailable while locked
            pass
    grab("volume_identifier", lambda: str(vol.volume_identifier) if vol.volume_identifier else None)
    grab("description", lambda: vol.description)
    grab("encryption_method", lambda: vol.encryption_method)
    grab("created", lambda: filetime(vol.get_creation_time_as_integer()))
    names = {0: "clear key", 0x0100: "TPM", 0x0200: "startup key", 0x0500: "TPM and PIN",
             0x0800: "recovery password", 0x2000: "password"}

    def prot():
        res = []
        for i in range(vol.number_of_key_protectors):
            kp = vol.get_key_protector(i)
            res.append({"type": names.get(kp.type, hex(kp.type)), "identifier": str(kp.identifier)})
        return res
    grab("key_protectors", prot)
    return out


def _unlock_luks(image, v: Volume) -> None:
    try:
        import pyluksde
    except ImportError:
        v.unlocked = False
        v.error = "LUKS volume: libluksde-python is not installed, the volume cannot be decrypted"
        return
    keys = _keys(image)
    for k in keys:
        vol = pyluksde.volume()
        try:
            vol.open_file_object(LibyalFileObject(v.source))
            vol.set_password(k)
            if vol.unlock():
                v._keep.append(vol)
                v.source = LibyalSource(vol, vol.get_size(), name=f"LUKS {v.id}")
                v.unlocked = True
                v.info["encryption"] = {"type": "luks", "encryption_method": vol.encryption_method,
                                        "volume_identifier": str(vol.volume_identifier)}
                v.fs_type = detect_fs(v.source)
                return
        except (IOError, OSError):
            pass
        vol.close()
    v.unlocked = False
    v.info["encryption"] = {"type": "luks"}
    v.error = (f"LUKS volume is locked: none of the {len(keys)} supplied password(s) unlocked it" if keys
               else "LUKS volume is locked: no password supplied")


def _setup_apfs(image, v: Volume) -> None:
    try:
        import pyfsapfs
    except ImportError:
        v.error = "APFS: libfsapfs-python is not installed"
        _setup_apfs_raw(image, v)
        return
    try:
        c = pyfsapfs.container()
        c.open_file_object(LibyalFileObject(v.source))
    except (IOError, OSError) as e:
        v.error = f"APFS container could not be opened: {e}"
        _setup_apfs_raw(image, v)
        return
    try:   # libfsapfs can open the container but fail on a volume superblock: use the built-in reader then
        for i in range(c.number_of_volumes):
            c.get_volume(i)
    except (IOError, OSError) as e:
        v.error = f"APFS volume could not be opened by libfsapfs: {e}"
        _setup_apfs_raw(image, v)
        return
    v._keep.append(c)
    v._apfs = (c, 0, threading.Lock())
    n = c.number_of_volumes
    v.info["apfs_volumes"] = n
    v.info["experimental"] = True
    extra = []
    for i in range(n):
        av = c.get_volume(i)
        target = v
        if i > 0:
            target = Volume(image, f"{v.id}.apfs{i + 1}", v.source, offset=v.offset, size=v.size, scheme=v.scheme,
                            ptype=v.type, guid=v.guid, index=v.index, parent=v.id)
            target.fs_type = "apfs"
            target._apfs = (c, i, v._apfs[2])
            target.info["experimental"] = True
            extra.append(target)
        target.label = av.name
        target._apfs_volume = av    # keep THIS handle: libfsapfs unlock state is per volume object
        if av.is_locked():
            ok = False
            for k in _keys(image):
                try:
                    av.set_password(k)
                    if av.unlock():
                        ok = True
                        break
                except (IOError, OSError):
                    pass
            target.encrypted = "apfs"
            target.unlocked = ok
            if not ok:
                target.error = "APFS volume is encrypted (FileVault) and locked: no supplied password unlocked it"
    if extra:
        v.info["apfs_extra_volumes"] = [e.id for e in extra]
        v._apfs_extra = extra


def _setup_apfs_raw(image, v: Volume) -> None:
    """Fallback when libfsapfs is missing / fails: enumerate the container's volumes with the built-in reader
    (unencrypted volumes only; FileVault volumes need libfsapfs and a password)."""
    try:
        from .filesystems import apfs_raw
        c = apfs_raw.Container(v.source)
        sbs = c.volume_superblocks()
    except Exception as e:  # noqa: BLE001
        v.error = f"{v.error or 'APFS'}; built-in APFS reader: {e}"
        return
    if not sbs:
        return
    reason = v.error
    v.error = None
    v.info["apfs_volumes"] = len(sbs)
    v.info["experimental"] = True
    v.info["apfs_reader"] = "built-in" + (f" ({reason})" if reason else "")
    extra = []
    for n, (_i, _pa, sb) in enumerate(sbs):
        target = v
        if n > 0:
            target = Volume(image, f"{v.id}.apfs{n + 1}", v.source, offset=v.offset, size=v.size, scheme=v.scheme,
                            ptype=v.type, guid=v.guid, index=v.index, parent=v.id)
            target.fs_type = "apfs"
            target.info["experimental"] = True
            extra.append(target)
        target._apfs_raw_index = n
        target.label = sb[704:960].split(b"\0")[0].decode("utf-8", "replace") or None
        if not struct.unpack_from("<Q", sb, 264)[0] & 1:     # APFS_FS_UNENCRYPTED clear
            target.encrypted = "apfs"
            target.unlocked = False
            target.error = ("APFS volume is encrypted (FileVault): libfsapfs-python and the password are needed "
                            "to decrypt it")
    if extra:
        v.info["apfs_extra_volumes"] = [e.id for e in extra]
        v._apfs_extra = extra


def _fs_label(v: Volume) -> str | None:
    try:
        b = v.source.read_at(0, 4096)
        if v.fs_type == "fat":
            off = 71 if b[82:87] == b"FAT32" else 43
            lab = b[off:off + 11].decode("latin-1").strip()
            return lab if lab and lab != "NO NAME" else None
        if v.fs_type == "ext":
            lab = b[1024 + 120:1024 + 136].split(b"\0")[0].decode("utf-8", "replace")
            return lab or None
    except Exception:  # noqa: BLE001
        return None
    return None


def _add_vss(image, v: Volume, vols: list, n: int) -> int:
    try:
        import pyvshadow
    except ImportError:
        v.info["vss_error"] = "libvshadow-python is not installed"
        return n
    try:
        vs = pyvshadow.volume()
        vs.open_file_object(LibyalFileObject(v.source))
    except (IOError, OSError) as e:
        v.info["vss_error"] = f"VSS catalog could not be read: {e}"
        return n
    v._keep.append(vs)
    lock = threading.Lock()
    pos = vols.index(v) + 1
    for i in range(vs.number_of_stores):
        st = vs.get_store(i)
        n += 1
        size = st.volume_size
        sv = Volume(image, f"vss{n}", LibyalSource(st, size, name=f"VSS store {i + 1} of {v.id}", lock=lock),
                    offset=None, size=size, scheme="vss", label=v.label, index=i + 1, parent=v.id)
        created = filetime(st.get_creation_time_as_integer())
        sv.info.update({"store_number": n, "store_index": i + 1, "parent": v.id, "created": created,
                        "created_iso": _iso(created), "identifier": str(st.identifier),
                        "copy_identifier": str(st.copy_identifier), "copy_set_identifier": str(st.copy_set_identifier)})
        sv.fs_type = detect_fs(sv.source)
        vols.insert(pos, sv)
        pos += 1
    v.info["vss_stores"] = vs.number_of_stores
    return n


# --------------------------------------------------------------------------- time helpers

_FILETIME_EPOCH = 116444736000000000


def filetime(v: int | None) -> float | None:
    if not v:
        return None
    return (v - _FILETIME_EPOCH) / 1e7


def _iso(t: float | None) -> str:
    if t is None:
        return ""
    try:
        return _dt.datetime.fromtimestamp(t, _dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""

