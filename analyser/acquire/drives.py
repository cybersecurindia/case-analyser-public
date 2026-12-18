"""Drive / volume listing for the acquisition wizard, privilege detection and source safety checks.

No new dependencies: Windows uses ctypes (DeviceIoControl: IOCTL_STORAGE_QUERY_PROPERTY for model / serial / bus /
removable, IOCTL_DISK_GET_LENGTH_INFO, IOCTL_DISK_GET_DRIVE_LAYOUT_EX for partitions,
IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS to map drive letters to disks); Linux reads /sys/block and /proc/mounts;
macOS runs ``diskutil list -plist`` / ``diskutil info -plist`` (system tool, plistlib).
Listing only opens devices with *query* access (no read or write of data on Windows: desired access 0).
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"

BUS_TYPES = {0: "Unknown", 1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "IEEE 1394", 5: "SSA", 6: "Fibre Channel", 7: "USB",
             8: "RAID", 9: "iSCSI", 10: "SAS", 11: "SATA", 12: "SD", 13: "MMC", 14: "Virtual",
             15: "File-backed virtual", 16: "Storage Spaces", 17: "NVMe", 18: "SCM", 19: "UFS"}


# ------------------------------------------------------------------------------------------ privileges
def elevation() -> dict:
    """{"elevated": bool, "note": str} - whether this process can open raw disks."""
    if IS_WIN:
        try:
            import ctypes
            ok = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:  # noqa: BLE001
            ok = False
        note = ("Running as Administrator: physical disks and volumes can be read." if ok else
                "Not running as Administrator: Windows only lets an elevated program read a physical disk or "
                "volume. Close Case Processor and start it again with right-click > Run as administrator. "
                "Files, folders and existing images can be imaged without it.")
        return {"elevated": ok, "note": note}
    euid = os.geteuid() if hasattr(os, "geteuid") else -1
    ok = euid == 0
    note = ("Running as root: block devices can be read." if ok else
            "Not running as root: reading a block device needs root (start with sudo) or membership of the "
            "'disk' group. Devices this account can read are marked readable.")
    return {"elevated": ok, "note": note}


# ------------------------------------------------------------------------------------------------ Linux
def _read(p: str) -> str | None:
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def _mounts() -> list[tuple[str, str, str, str]]:
    """(device, mountpoint, fstype, options) from /proc/mounts."""
    out = []
    txt = _read("/proc/mounts") or ""
    for line in txt.splitlines():
        parts = line.split()
        if len(parts) >= 4:
            mp = parts[1].replace("\\040", " ")
            out.append((parts[0], mp, parts[2], parts[3]))
    return out


def _linux_bus(name: str) -> str:
    try:
        real = os.path.realpath(f"/sys/block/{name}")
    except OSError:
        return "Unknown"
    low = real.lower()
    if "/usb" in low:
        return "USB"
    if name.startswith("nvme"):
        return "NVMe"
    if name.startswith("mmcblk"):
        return "SD/MMC"
    if "/virtio" in low or name.startswith("vd"):
        return "Virtual"
    if name.startswith("loop"):
        return "Loop (file-backed)"
    if "/ata" in low:
        return "ATA/SATA"
    if "/host" in low:
        return "SCSI/SAS"
    return "Unknown"


def _linux_drives() -> list[dict]:
    base = "/sys/block"
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    mounts = _mounts()
    for name in names:
        if name.startswith(("ram", "zram", "fd")):
            continue
        d = os.path.join(base, name)
        size_s = _read(os.path.join(d, "size"))
        if not size_s or int(size_s) == 0:
            continue
        lbs = int(_read(os.path.join(d, "queue", "logical_block_size")) or 512)
        dev = f"/dev/{name}"
        parts = []
        for p in sorted(os.listdir(d)):
            if p.startswith(name) and os.path.isfile(os.path.join(d, p, "partition")):
                psz = int(_read(os.path.join(d, p, "size")) or 0) * 512
                pdev = f"/dev/{p}"
                mps = [(m[1], m[2], "rw" in m[3].split(",")) for m in mounts if m[0] == pdev]
                parts.append({"path": pdev, "name": p, "size": psz,
                              "start_sector": int(_read(os.path.join(d, p, "start")) or 0),
                              "mounts": [{"mountpoint": a, "fstype": b, "writable": c} for a, b, c in mps]})
        own = [(m[1], m[2], "rw" in m[3].split(",")) for m in mounts if m[0] == dev]
        model = " ".join(x for x in (_read(os.path.join(d, "device", "vendor")),
                                     _read(os.path.join(d, "device", "model"))) if x) or None
        serial = _read(os.path.join(d, "device", "serial")) or _read(os.path.join(d, "serial"))
        if not serial and name.startswith("loop"):
            serial = None
        backing = _read(os.path.join(d, "loop", "backing_file")) if name.startswith("loop") else None
        if name.startswith("loop") and not backing:
            continue
        out.append({
            "path": dev, "name": name, "kind": "device", "size": int(size_s) * 512, "sector_size": lbs,
            "model": model, "serial": serial, "bus": _linux_bus(name),
            "removable": _read(os.path.join(d, "removable")) == "1",
            "read_only_media": _read(os.path.join(d, "ro")) == "1",
            "readable": os.access(dev, os.R_OK), "backing_file": backing,
            "partitions": parts,
            "mounts": [{"mountpoint": a, "fstype": b, "writable": c} for a, b, c in own],
        })
    return out


# ---------------------------------------------------------------------------------------------- Windows
def _win_drives() -> tuple[list[dict], list[dict]]:  # pragma: no cover - exercised on Windows only
    import ctypes
    import struct
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    INVALID = wintypes.HANDLE(-1).value

    def open_query(p):
        h = k32.CreateFileW(p, 0, 3, None, 3, 0, None)   # access 0 = query only, share read|write, OPEN_EXISTING
        return None if h in (None, INVALID) else h

    def ioctl(h, code, inbuf=None, out_size=4096):
        buf = ctypes.create_string_buffer(out_size)
        ret = wintypes.DWORD()
        ib = ctypes.create_string_buffer(inbuf) if inbuf else None
        ok = k32.DeviceIoControl(h, code, ib, len(inbuf) if inbuf else 0, buf, out_size, ctypes.byref(ret), None)
        return buf.raw[:ret.value] if ok else None

    IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
    IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
    IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x000700A0
    IOCTL_DISK_GET_DRIVE_LAYOUT_EX = 0x00070050
    IOCTL_DISK_GET_PARTITION_INFO_EX = 0x00070048
    IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000

    def cstr(raw, off):
        if not off or off >= len(raw):
            return None
        end = raw.find(b"\0", off)
        s = raw[off:end if end >= 0 else None].decode("ascii", "replace").strip()
        return s or None

    sysdrive = (os.environ.get("SystemDrive") or "C:").rstrip("\\").upper()
    vols = []
    letters_by_disk: dict[int, list[str]] = {}
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if not mask & (1 << i):
            continue
        letter = f"{chr(65 + i)}:"
        dtype = k32.GetDriveTypeW(letter + "\\")
        if dtype not in (2, 3):                 # removable, fixed
            continue
        label = ctypes.create_unicode_buffer(261)
        fs = ctypes.create_unicode_buffer(261)
        serial = wintypes.DWORD()
        k32.GetVolumeInformationW(letter + "\\", label, 261, ctypes.byref(serial), None, None, fs, 261)
        size = None
        disks = []
        h = open_query(f"\\\\.\\{letter}")
        if h:
            try:
                # query-only handle: IOCTL_DISK_GET_LENGTH_INFO needs read access, partition info does not
                r = ioctl(h, IOCTL_DISK_GET_PARTITION_INFO_EX, out_size=256)
                size = struct.unpack_from("<q", r, 16)[0] if r and len(r) >= 24 else None
                if size is None:
                    r = ioctl(h, IOCTL_DISK_GET_LENGTH_INFO, out_size=8)
                    size = struct.unpack("<q", r[:8])[0] if r else None
                r = ioctl(h, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, out_size=4096)
                if r:
                    (n,) = struct.unpack_from("<I", r, 0)
                    for j in range(n):
                        dn, _start, _len = struct.unpack_from("<Iqq", r, 8 + j * 24)
                        disks.append(dn)
                        letters_by_disk.setdefault(dn, []).append(letter)
            finally:
                k32.CloseHandle(h)
        vols.append({"path": f"\\\\.\\{letter}", "name": letter, "kind": "volume", "size": size,
                     "label": label.value or None, "filesystem": fs.value or None,
                     "volume_serial": f"{serial.value >> 16:04X}-{serial.value & 0xFFFF:04X}",
                     "removable": dtype == 2, "disks": disks, "system": letter.upper() == sysdrive,
                     "mounts": [{"mountpoint": letter + "\\", "fstype": fs.value, "writable": True}]})
    drives = []
    for n in range(64):
        p = f"\\\\.\\PhysicalDrive{n}"
        h = open_query(p)
        if not h:
            continue
        try:
            q = struct.pack("<II", 0, 0) + b"\0" * 4     # StorageDeviceProperty, PropertyStandardQuery
            r = ioctl(h, IOCTL_STORAGE_QUERY_PROPERTY, q, 4096) or b""
            model = serial = None
            bus = "Unknown"
            removable = False
            if len(r) >= 36:
                removable = bool(r[10])
                vendor_off, product_off, _rev_off, serial_off, bus_type = struct.unpack_from("<IIIII", r, 12)
                model = " ".join(x for x in (cstr(r, vendor_off), cstr(r, product_off)) if x) or None
                serial = cstr(r, serial_off)
                bus = BUS_TYPES.get(bus_type, str(bus_type))
            g = ioctl(h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, out_size=256)   # FILE_ANY_ACCESS
            ss = struct.unpack_from("<I", g, 20)[0] if g and len(g) >= 24 else 512
            size = struct.unpack_from("<q", g, 24)[0] if g and len(g) >= 32 else None
            if size is None:
                r = ioctl(h, IOCTL_DISK_GET_LENGTH_INFO, out_size=8)
                size = struct.unpack("<q", r[:8])[0] if r else None
            parts = []
            lay = ioctl(h, IOCTL_DISK_GET_DRIVE_LAYOUT_EX, out_size=65536)
            if lay and len(lay) >= 48:
                style, count = struct.unpack_from("<II", lay, 0)
                for j in range(min(count, 128)):
                    off = 48 + j * 144
                    if off + 32 > len(lay):
                        break
                    pstyle, start, length, pnum = struct.unpack_from("<I4xqqI", lay, off)
                    if length > 0:
                        parts.append({"number": pnum, "start_offset": start, "size": length,
                                      "start_sector": start // (ss or 512)})
        finally:
            k32.CloseHandle(h)
        letters = letters_by_disk.get(n, [])
        drives.append({"path": p, "name": f"PhysicalDrive{n}", "kind": "device", "size": size, "sector_size": ss,
                       "model": model, "serial": serial, "bus": bus, "removable": removable,
                       "partitions": parts, "volumes": letters,
                       "system": sysdrive in [x.upper() for x in letters],
                       "mounts": [{"mountpoint": x + "\\", "fstype": None, "writable": True} for x in letters]})
    return drives, vols


# ------------------------------------------------------------------------------------------------- macOS
def _mac_drives() -> list[dict]:  # pragma: no cover - exercised on macOS only
    try:
        lst = plistlib.loads(subprocess.run(["diskutil", "list", "-plist"], capture_output=True, timeout=20).stdout)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for d in lst.get("AllDisksAndPartitions", []):
        ident = d.get("DeviceIdentifier")
        if not ident:
            continue
        try:
            info = plistlib.loads(subprocess.run(["diskutil", "info", "-plist", ident], capture_output=True,
                                                 timeout=20).stdout)
        except Exception:  # noqa: BLE001
            info = {}
        parts = [{"path": f"/dev/{p.get('DeviceIdentifier')}", "name": p.get("DeviceIdentifier"),
                  "size": p.get("Size"), "label": p.get("VolumeName"),
                  "mounts": [{"mountpoint": p["MountPoint"], "fstype": p.get("Content"), "writable": True}]
                  if p.get("MountPoint") else []}
                 for p in d.get("Partitions", []) + d.get("APFSVolumes", [])]
        out.append({"path": f"/dev/{ident}", "name": ident, "kind": "device", "size": d.get("Size") or info.get("Size"),
                    "sector_size": info.get("DeviceBlockSize") or 512, "model": info.get("MediaName"),
                    "serial": None, "bus": info.get("BusProtocol") or "Unknown",
                    "removable": bool(info.get("Removable") or info.get("RemovableMedia") or info.get("Ejectable")),
                    "system": any(p.get("MountPoint") == "/" for p in d.get("Partitions", []) + d.get("APFSVolumes", [])),
                    "virtual": info.get("VirtualOrPhysical") == "Virtual", "partitions": parts,
                    "readable": os.access(f"/dev/r{ident}", os.R_OK),
                    "mounts": [m for p in parts for m in p["mounts"]]})
    return out


# ------------------------------------------------------------------------------------------------ public
def list_sources() -> dict:
    """Drives and volumes on this computer, plus the privilege status."""
    out = {"platform": "windows" if IS_WIN else "macos" if IS_MAC else "linux", **elevation(),
           "drives": [], "volumes": [], "errors": []}
    try:
        if IS_WIN:
            out["drives"], out["volumes"] = _win_drives()
        elif IS_MAC:
            out["drives"] = _mac_drives()
        else:
            drives = _linux_drives()
            out["drives"] = drives
            out["volumes"] = [dict(p, kind="volume", parent=d["path"], sector_size=d["sector_size"],
                                   readable=os.access(p["path"], os.R_OK))
                              for d in drives for p in d["partitions"]]
            root_devs = {m[0] for m in _mounts() if m[1] == "/"}
            for d in drives:
                d["system"] = d["path"] in root_devs or any(p["path"] in root_devs for p in d["partitions"])
    except Exception as e:  # noqa: BLE001 - listing is advisory; the user can still type a path
        out["errors"].append(f"{type(e).__name__}: {e}")
    return out


def source_warnings(kind: str, path: str) -> list[str]:
    """Advisory warnings shown before imaging (never blocking): mounted writable volumes, system disk."""
    warns: list[str] = []
    if kind not in ("device", "volume"):
        return warns
    if IS_WIN:
        try:
            drives, vols = _win_drives()
        except Exception:  # noqa: BLE001
            return warns
        for v in vols:
            if v["path"].lower() == path.lower() or (kind == "device" and any(
                    f"\\\\.\\PhysicalDrive{n}".lower() == path.lower() for n in v.get("disks", []))):
                if v.get("system"):
                    warns.append(f"{v['name']} is the running Windows system volume: it changes while it is "
                                 "imaged, so the image will not be a consistent point-in-time copy and its hash "
                                 "cannot be reproduced from the live disk. Prefer imaging it from a boot/forensic "
                                 "environment or through a hardware write-blocker on another computer.")
                else:
                    warns.append(f"{v['name']} is mounted read-write by Windows; files may change during "
                                 "imaging. Use a hardware write-blocker for evidence media.")
        return warns
    mounts = _mounts()
    root = {m[0] for m in mounts if m[1] == "/"}
    seen: set[str] = set()
    for dev, mp, fs, opts in mounts:
        if dev in seen:
            continue
        if dev == path or (kind == "device" and dev.startswith(path) and dev != path and
                           dev[len(path):].lstrip("p").isdigit()):
            seen.add(dev)
            if dev in root:
                warns.append(f"{dev} is the running system's root file system ({mp}); it changes while it is "
                             "imaged - the image will not be a consistent copy.")
            elif "rw" in opts.split(","):
                warns.append(f"{dev} is mounted read-write at {mp}; the operating system may write to it during "
                             "imaging. Unmount it or use a hardware write-blocker.")
    return warns


def same_device(dest_dir: str, kind: str, source_path: str) -> bool:
    """True if the destination folder is on the source disk/volume (Linux/macOS best effort; Windows by letter)."""
    if kind not in ("device", "volume"):
        return False
    try:
        if IS_WIN:
            letter = os.path.splitdrive(os.path.abspath(dest_dir))[0].upper()
            if kind == "volume":
                return source_path.upper().endswith(letter)
            _drives, vols = _win_drives()
            for v in vols:
                if v["name"].upper() == letter:
                    return any(f"\\\\.\\PhysicalDrive{n}".lower() == source_path.lower() for n in v.get("disks", []))
            return False
        st = os.stat(dest_dir)
        for dev, mp, _fs, _o in _mounts():
            try:
                if os.stat(mp).st_dev == st.st_dev and (dev == source_path or dev.startswith(source_path)):
                    return True
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        return False
    return False
