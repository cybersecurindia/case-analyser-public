"""Registry hive artifacts: SYSTEM, SOFTWARE, SAM, NTUSER.DAT, UsrClass.dat, Amcache.hve.

The hive kind is decided by STRUCTURE (root subkeys), the embedded file name and the item name are hints only, so a
renamed export ("SYSTEM_copy", "ravi_ntuser.dat") is still recognised. Every artifact's locator is
``win:reg:<KIND>:<key path>[|<value>]``. Times: key last-written and FILETIME values are UTC; SYSTEMTIME values that
Windows records in LOCAL time (NetworkList profiles) are kept as ``*_local`` strings and converted to UTC only by the
Windows feature at finalise, using the SYSTEM hive's time zone (recorded as derived).
"""
from __future__ import annotations

import codecs
import re
import struct
from typing import Optional

from ._common import (Capped, art, asciiz, filetime, guid, iso, naive_iso, sid, systemtime, tz_from_registry,
                      unix_ts, utf16z)
from .regf import Hive, Key
from .shellitems import expand_known, join_path, list_path, parse_item

SRC = "registry"
PROPS_GUID = "{83da6326-97a6-4088-9453-a1923f573b29}"


def hive_kind(h: Hive, name: str = "") -> str:
    subs = {k.name.lower() for k in h.root.subkeys()}
    emb = (h.embedded_name or "").lower()
    low = (name or "").lower()
    if "select" in subs and any(s.startswith("controlset") for s in subs):
        return "SYSTEM"
    if subs == {"sam"} or ("sam" in subs and h.root.get("SAM\\Domains") is not None):
        return "SAM"
    if "policy" in subs and ("secrets" in subs or "cache" in subs or "rxact" in subs or "sam" in subs):
        return "SECURITY"
    if "root" in subs and (h.root.get("Root\\InventoryApplicationFile") is not None or
                           h.root.get("Root\\File") is not None or "amcache" in emb or "amcache" in low):
        return "AMCACHE"
    if "local settings" in subs or "usrclass" in emb or "usrclass" in low:
        return "USRCLASS"
    if "software" in subs and ("control panel" in subs or "environment" in subs or "appevents" in subs or
                               "ntuser" in emb or "ntuser" in low):
        return "NTUSER"
    if "microsoft" in subs and h.root.get("Microsoft\\Windows NT\\CurrentVersion") is not None:
        return "SOFTWARE"
    if "ntuser" in emb or "ntuser" in low:
        return "NTUSER"
    for k in ("system", "software", "sam", "security"):
        if emb.endswith("\\" + k) or low == k:
            return k.upper()
    return "OTHER"


class Ctx:
    def __init__(self, kind: str, limit: int, user: Optional[str] = None):
        self.kind = kind
        self.arts = Capped(limit)
        self.lines: list[str] = []
        self.meta: dict = {}
        self.ents: list = []
        self.user = user

    def add(self, type_, ts, title, data, path, value: Optional[str] = None):
        loc = "reg:%s:%s" % (self.kind, path) + ("|" + value if value else "")
        if self.user and "user" not in data:
            data = {**data, "user": self.user}
        data = {"hive": self.kind, "key": path, **data}
        self.arts.add(art(type_, ts, title, data, loc, SRC))
        self.lines.append(((iso(ts) or "") + "  " + title).strip())


def _vals(k: Optional[Key]) -> dict:
    if k is None:
        return {}
    return {v.name: v.value for v in k.values()}


def _s(v) -> Optional[str]:
    if v is None or isinstance(v, bytes):
        return None
    if isinstance(v, list):
        return "; ".join(str(x) for x in v)
    s = str(v).strip()
    return s or None


def _mru_order(k: Key) -> list[str]:
    """Value names in MRU order (MRUListEx DWORD list, or MRUList letters), most recent first."""
    v = k.value("MRUListEx")
    if v is not None and isinstance(v.raw, bytes):
        out = []
        for i in range(len(v.raw) // 4):
            n = struct.unpack_from("<I", v.raw, 4 * i)[0]
            if n == 0xFFFFFFFF:
                break
            out.append(str(n))
        return out
    v = k.val("MRUList")
    if isinstance(v, str):
        return list(v)
    return [x.name for x in k.values() if x.name.lower() not in ("mrulistex", "mrulist")]


# ======================================================================= SYSTEM
def _current_cs(h: Hive) -> tuple[str, Optional[Key]]:
    cur = h.root.get("Select")
    n = cur.val("Current") if cur else None
    name = "ControlSet%03d" % n if isinstance(n, int) else "ControlSet001"
    cs = h.root.subkey(name) or h.root.subkey("ControlSet001")
    return (cs.name if cs else name), cs


def _dev_prop_time(inst: Key, code: int) -> Optional[float]:
    p = inst.get("Properties\\" + PROPS_GUID)
    if p is None:
        return None
    for k in p.subkeys():
        try:
            if int(k.name, 16) != code:
                continue
        except ValueError:
            continue
        for v in k.values():
            if isinstance(v.raw, bytes) and len(v.raw) == 8:
                return filetime(v.raw)
        sub = k.subkey("00000000")
        if sub is not None:
            for v in sub.values():
                if isinstance(v.raw, bytes) and len(v.raw) == 8:
                    return filetime(v.raw)
    return None


def _mounted(h: Hive) -> list[dict]:
    out = []
    md = h.root.get("MountedDevices")
    for v in (md.values() if md else []):
        raw = v.raw if isinstance(v.raw, bytes) else b""
        d = {"name": v.name}
        if len(raw) == 12:
            d["disk_signature"] = raw[:4][::-1].hex()
            d["partition_offset"] = struct.unpack_from("<Q", raw, 4)[0]
            d["kind"] = "MBR partition"
        elif raw[:8] == b"DMIO:ID:" and len(raw) >= 24:
            d["kind"] = "GPT partition"
            d["partition_guid"] = guid(raw, 8)
        else:
            try:
                s = raw.decode("utf-16-le").strip("\0")
            except UnicodeDecodeError:
                s = ""
            if s and s.isprintable():
                d["device"] = s
                d["kind"] = "device path"
        m = re.match(r"\\DosDevices\\([A-Z]:)$", v.name, re.I)
        if m:
            d["drive_letter"] = m.group(1).upper()
        m = re.search(r"Volume(\{[0-9a-f-]+\})", v.name, re.I)
        if m:
            d["volume_guid"] = m.group(1).upper()
        out.append(d)
    return out


def parse_system(h: Hive, c: Ctx) -> None:
    csname, cs = _current_cs(h)
    if cs is None:
        return
    c.meta["control_set"] = csname
    comp = cs.get("Control\\ComputerName\\ComputerName")
    cname = _s(comp.val("ComputerName")) if comp else None
    tzk = cs.get("Control\\TimeZoneInformation")
    tz = tz_from_registry(_vals(tzk)) if tzk else None
    win = cs.get("Control\\Windows")
    shut = filetime(win.val("ShutdownTime")) if win and isinstance(win.val("ShutdownTime"), bytes) else None
    if cname:
        c.add("win.system", None, f"Computer name: {cname}", {"kind": "computer_name", "computer_name": cname},
              f"{csname}\\Control\\ComputerName\\ComputerName", "ComputerName")
        c.meta["computer_name"] = cname
    if tz:
        c.add("win.system", tzk.last_written, f"Time zone: {tz.get('key_name') or tz.get('standard_name')} "
              f"({tz['utc_offset']} standard)", {"kind": "timezone", "timezone": tz},
              f"{csname}\\Control\\TimeZoneInformation")
        c.meta["timezone"] = tz
    if shut:
        c.add("win.system", shut, "Last clean shutdown", {"kind": "shutdown", "shutdown_time": iso(shut)},
              f"{csname}\\Control\\Windows", "ShutdownTime")
    # last logged-on / product type
    po = cs.get("Control\\ProductOptions")
    if po is not None and _s(po.val("ProductType")):
        c.meta["product_type"] = _s(po.val("ProductType"))

    # ---- mounted devices
    mounted = _mounted(h)
    md_key = h.root.get("MountedDevices")
    for d in mounted:
        if d.get("drive_letter") or d.get("device"):
            t = "Mounted device %s → %s" % (d.get("drive_letter") or d.get("volume_guid") or d["name"],
                                            d.get("device") or d.get("kind") or "")
            c.add("win.mounted_device", None, t, d, "MountedDevices", d["name"])
    _ = md_key

    # ---- USB storage
    devs = {}
    usbstor = cs.get("Enum\\USBSTOR")
    for cls in (usbstor.subkeys() if usbstor else []):
        m = re.match(r"(?i)(\w+)&Ven_([^&]*)&Prod_([^&]*)(?:&Rev_(.*))?", cls.name)
        for inst in cls.subkeys():
            serial = inst.name
            ser_clean = serial[:-2] if re.search(r"&\d$", serial) and serial[1:2] != "&" else serial
            d = {"device_class": m.group(1) if m else None, "vendor": (m.group(2) if m else "").replace("_", " ") or None,
                 "product": (m.group(3) if m else "").replace("_", " ") or None,
                 "revision": m.group(4) if m else None, "serial": ser_clean, "instance_id": serial,
                 "friendly_name": _s(inst.val("FriendlyName")), "parent_id_prefix": _s(inst.val("ParentIdPrefix")),
                 "bus": "USBSTOR", "class_key": cls.name}
            fi = _dev_prop_time(inst, 0x64)
            inst_t = _dev_prop_time(inst, 0x65)
            la = _dev_prop_time(inst, 0x66)
            lr = _dev_prop_time(inst, 0x67)
            d.update({"first_install": iso(fi), "install": iso(inst_t), "last_arrival": iso(la),
                      "last_removal": iso(lr), "key_last_written": iso(inst.last_written)})
            d["first_connected"] = iso(fi or inst_t)
            d["last_connected"] = iso(la or inst.last_written)
            devs[(ser_clean.lower(), "USBSTOR")] = (d, f"{csname}\\Enum\\USBSTOR\\{cls.name}\\{serial}",
                                                    fi or inst_t or la or inst.last_written)
    usb = cs.get("Enum\\USB")
    vidpid = {}
    for cls in (usb.subkeys() if usb else []):
        m = re.match(r"(?i)VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", cls.name)
        if not m:
            continue
        for inst in cls.subkeys():
            vidpid[inst.name.lower()] = (m.group(1).upper(), m.group(2).upper(), inst, cls.name)
    for (ser, _bus), (d, path, ts) in devs.items():
        vp = vidpid.get(ser)
        if vp:
            d["vid"], d["pid"] = vp[0], vp[1]
            d["usb_key_last_written"] = iso(vp[2].last_written)
    # non-storage USB devices with a serial-like instance (phones via MTP, etc.)
    for inst_name, (vid, pid, inst, clsname) in vidpid.items():
        if (inst_name, "USBSTOR") in devs or "&" in inst_name:
            continue
        fn = _s(inst.val("FriendlyName")) or _s(inst.val("DeviceDesc"))
        if fn and "@" in fn and ";" in fn:
            fn = fn.split(";")[-1]
        svc = _s(inst.val("Service"))
        if svc and svc.lower() in ("usbhub", "usbhub3", "usbccgp", "hidusb", "usbstor"):
            if svc.lower() != "usbstor" and not fn:
                continue
        fi = _dev_prop_time(inst, 0x64)
        la = _dev_prop_time(inst, 0x66)
        d = {"bus": "USB", "vid": vid, "pid": pid, "serial": inst.name, "instance_id": inst.name,
             "friendly_name": fn, "service": svc, "first_install": iso(fi), "last_arrival": iso(la),
             "last_removal": iso(_dev_prop_time(inst, 0x67)), "key_last_written": iso(inst.last_written),
             "first_connected": iso(fi), "last_connected": iso(la or inst.last_written), "class_key": clsname}
        devs[(inst_name, "USB")] = (d, f"{csname}\\Enum\\USB\\{clsname}\\{inst.name}", fi or la or inst.last_written)
    # drive letters / volume GUIDs from MountedDevices
    for (ser, _bus), (d, path, ts) in devs.items():
        keys = [k for k in (ser, (d.get("parent_id_prefix") or "").lower()) if k]
        for m_ in mounted:
            dev = (m_.get("device") or "").lower()
            if dev and any("#" + k in dev for k in keys):
                if m_.get("drive_letter"):
                    d.setdefault("drive_letters", []).append(m_["drive_letter"])
                if m_.get("volume_guid"):
                    d.setdefault("volume_guids", []).append(m_["volume_guid"])
    for (ser, bus), (d, path, ts) in sorted(devs.items(), key=lambda kv: kv[1][2] or 0):
        name = d.get("friendly_name") or " ".join(x for x in (d.get("vendor"), d.get("product")) if x) or \
            ("VID_%s PID_%s" % (d.get("vid"), d.get("pid")))
        title = f"USB device: {name} (serial {d['serial']})"
        if d.get("drive_letters"):
            title += " → " + ", ".join(d["drive_letters"])
        c.add("win.usb", ts, title, d, path)
    c.meta["usb_devices"] = len(devs)

    # ---- network interfaces
    ifs = cs.get("Services\\Tcpip\\Parameters\\Interfaces")
    names = {}
    net = cs.get("Control\\Network\\{4D36E972-E325-11CE-BFC1-08002BE10318}")
    for k in (net.subkeys() if net else []):
        conn = k.subkey("Connection")
        if conn is not None and _s(conn.val("Name")):
            names[k.name.upper()] = _s(conn.val("Name"))
    for k in (ifs.subkeys() if ifs else []):
        v = _vals(k)
        ip = _s(v.get("DhcpIPAddress")) or _s(v.get("IPAddress"))
        if not ip or ip in ("0.0.0.0",):
            if not _s(v.get("DhcpDomain")) and not _s(v.get("Domain")):
                continue
        lease = unix_ts(v.get("LeaseObtainedTime"))
        d = {"interface_guid": k.name.upper(), "name": names.get(k.name.upper()), "ip_address": ip,
             "dhcp": bool(v.get("EnableDHCP")), "dhcp_server": _s(v.get("DhcpServer")),
             "gateway": _s(v.get("DhcpDefaultGateway")) or _s(v.get("DefaultGateway")),
             "dns": _s(v.get("DhcpNameServer")) or _s(v.get("NameServer")),
             "domain": _s(v.get("DhcpDomain")) or _s(v.get("Domain")), "subnet": _s(v.get("DhcpSubnetMask")) or
             _s(v.get("SubnetMask")), "lease_obtained": iso(lease),
             "lease_expires": iso(unix_ts(v.get("LeaseTerminatesTime")))}
        if ip:
            for one in str(ip).split(";"):
                one = one.strip()
                if one and one != "0.0.0.0":
                    c.ents.append(("ip", one, one))
        c.add("win.network.interface", lease or k.last_written,
              f"Network interface {d['name'] or k.name}: {ip or 'no address'}", d,
              f"{csname}\\Services\\Tcpip\\Parameters\\Interfaces\\{k.name}")

    # ---- BAM / DAM (background activity moderator): last execution per user
    for base in ("Services\\bam\\State\\UserSettings", "Services\\bam\\UserSettings",
                 "Services\\dam\\State\\UserSettings", "Services\\dam\\UserSettings"):
        bk = cs.get(base)
        for uk in (bk.subkeys() if bk else []):
            for v in uk.values():
                if not isinstance(v.raw, bytes) or len(v.raw) < 8 or v.name.lower() in ("version", "sequencenumber"):
                    continue
                ts = filetime(v.raw[:8])
                exe = v.name
                short = re.split(r"[\\/]", exe)[-1]
                c.add("win.bam", ts, f"Executed (BAM): {short}",
                      {"path": exe, "name": short, "user_sid": uk.name, "basis": base.split("\\")[1].upper()},
                      f"{csname}\\{base}\\{uk.name}", exe)

    _extra("shimcache", "add_from_system", h, c)
    _extra("regextra", "add_from_system", h, c)


def _extra(mod: str, fn: str, h: Hive, c: Ctx) -> None:
    """os-artifacts modules (shimcache / tasks / usbextra / remote_access / regextra): a failure never loses the hive."""
    import importlib
    try:
        getattr(importlib.import_module(f"{__package__}.{mod}"), fn)(h, c)
    except Exception as e:  # noqa: BLE001
        c.meta.setdefault("extra_errors", {})[mod] = f"{type(e).__name__}: {str(e)[:200]}"


# ======================================================================= SOFTWARE
def parse_software(h: Hive, c: Ctx) -> None:
    cv = h.root.get("Microsoft\\Windows NT\\CurrentVersion")
    if cv is not None:
        v = _vals(cv)
        inst = filetime(v["InstallTime"]) if isinstance(v.get("InstallTime"), int) else None
        inst = inst or unix_ts(v.get("InstallDate"))
        build = _s(v.get("CurrentBuildNumber")) or _s(v.get("CurrentBuild"))
        if build and isinstance(v.get("UBR"), int):
            build += ".%d" % v["UBR"]
        os_ = {"product_name": _s(v.get("ProductName")), "edition": _s(v.get("EditionID")),
               "display_version": _s(v.get("DisplayVersion")) or _s(v.get("ReleaseId")),
               "version": _s(v.get("CurrentVersion")), "build": build, "csd_version": _s(v.get("CSDVersion")),
               "install_date": iso(inst), "registered_owner": _s(v.get("RegisteredOwner")),
               "registered_organization": _s(v.get("RegisteredOrganization")),
               "product_id": _s(v.get("ProductId")), "system_root": _s(v.get("SystemRoot")),
               "path_name": _s(v.get("PathName"))}
        try:
            if os_["product_name"] and "Windows 10" in os_["product_name"] and int((build or "0").split(".")[0]) >= 22000:
                os_["product_name_note"] = "Build ≥ 22000 is Windows 11 (Windows 11 still records 'Windows 10' here)"
        except ValueError:
            pass
        title = "Operating system: " + " ".join(x for x in (os_["product_name"], os_["display_version"]) if x)
        if build:
            title += f" (build {build})"
        c.add("win.system", None, title, {"kind": "os", "os": {k: x for k, x in os_.items() if x}},
              "Microsoft\\Windows NT\\CurrentVersion")
        if inst:
            c.add("win.system", inst, "Windows installed", {"kind": "install_date", "install_date": iso(inst)},
                  "Microsoft\\Windows NT\\CurrentVersion", "InstallDate")
        if os_["registered_owner"]:
            c.add("win.system", None, f"Registered owner: {os_['registered_owner']}",
                  {"kind": "registered_owner", "registered_owner": os_["registered_owner"],
                   "registered_organization": os_["registered_organization"]},
                  "Microsoft\\Windows NT\\CurrentVersion", "RegisteredOwner")
        c.meta["os"] = {k: x for k, x in os_.items() if x}

    # ---- profiles (SID -> user folder)
    pl = h.root.get("Microsoft\\Windows NT\\CurrentVersion\\ProfileList")
    for k in (pl.subkeys() if pl else []):
        p = _s(k.val("ProfileImagePath"))
        if not p:
            continue
        lo, hi = k.val("LocalProfileLoadTimeLow"), k.val("LocalProfileLoadTimeHigh")
        load = filetime((hi << 32) | lo) if isinstance(lo, int) and isinstance(hi, int) else None
        user = re.split(r"[\\/]", p)[-1]
        c.add("win.user", k.last_written, f"User profile: {user} ({k.name})",
              {"kind": "profile", "sid": k.name, "username": user, "profile_path": p, "last_load": iso(load),
               "source_hive": "SOFTWARE"},
              f"Microsoft\\Windows NT\\CurrentVersion\\ProfileList\\{k.name}")

    # ---- installed programs
    for base in ("Microsoft\\Windows\\CurrentVersion\\Uninstall",
                 "Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall"):
        uk = h.root.get(base)
        for k in (uk.subkeys() if uk else []):
            v = _vals(k)
            name = _s(v.get("DisplayName"))
            if not name:
                continue
            idate = _s(v.get("InstallDate"))
            its = None
            if idate and re.fullmatch(r"\d{8}", idate):
                import datetime as _dt
                try:
                    its = _dt.datetime(int(idate[:4]), int(idate[4:6]), int(idate[6:]),
                                       tzinfo=_dt.timezone.utc).timestamp()
                except ValueError:
                    its = None
            c.add("win.program.installed", its or k.last_written, f"Installed: {name}"
                  + (f" {_s(v.get('DisplayVersion'))}" if _s(v.get("DisplayVersion")) else ""),
                  {"name": name, "version": _s(v.get("DisplayVersion")), "publisher": _s(v.get("Publisher")),
                   "install_date": idate, "install_location": _s(v.get("InstallLocation")),
                   "uninstall": _s(v.get("UninstallString")), "key_last_written": iso(k.last_written),
                   "ts_basis": "InstallDate (date only)" if its else "key last written",
                   "arch": "32-bit" if base.startswith("Wow") else None},
                  f"{base}\\{k.name}")

    # ---- run keys
    for base in ("Microsoft\\Windows\\CurrentVersion\\Run", "Microsoft\\Windows\\CurrentVersion\\RunOnce",
                 "Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\Run",
                 "Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\RunOnce",
                 "Microsoft\\Windows\\CurrentVersion\\Policies\\Explorer\\Run"):
        _run_key(h.root.get(base), base, c)

    # ---- network list (Wi-Fi / wired networks the machine joined)
    sigs = {}
    for kind in ("Managed", "Unmanaged"):
        sk = h.root.get("Microsoft\\Windows NT\\CurrentVersion\\NetworkList\\Signatures\\" + kind)
        for k in (sk.subkeys() if sk else []):
            v = _vals(k)
            g = (_s(v.get("ProfileGuid")) or "").upper()
            mac = v.get("DefaultGatewayMac")
            sigs[g] = {"gateway_mac": ":".join("%02x" % x for x in mac) if isinstance(mac, bytes) and len(mac) == 6
                       else None, "dns_suffix": _s(v.get("DnsSuffix")), "first_network": _s(v.get("FirstNetwork")),
                       "managed": kind == "Managed"}
    prof = h.root.get("Microsoft\\Windows NT\\CurrentVersion\\NetworkList\\Profiles")
    nt = {0x06: "Wired", 0x17: "Mobile broadband", 0x47: "Wireless", 0xF3: "Mobile broadband"}
    for k in (prof.subkeys() if prof else []):
        v = _vals(k)
        name = _s(v.get("ProfileName")) or _s(v.get("Description")) or k.name
        created = systemtime(v["DateCreated"]) if isinstance(v.get("DateCreated"), bytes) else None
        last = systemtime(v["DateLastConnected"]) if isinstance(v.get("DateLastConnected"), bytes) else None
        ntype = nt.get(v.get("NameType"), "Type 0x%02X" % v["NameType"] if isinstance(v.get("NameType"), int) else None)
        d = {"profile_name": name, "description": _s(v.get("Description")), "network_type": ntype,
             "category": {0: "Public", 1: "Private", 2: "Domain"}.get(v.get("Category")),
             "first_connected_local": naive_iso(created), "last_connected_local": naive_iso(last),
             "local_time_fields": ["first_connected_local", "last_connected_local"],
             "profile_guid": k.name.upper(), "key_last_written": iso(k.last_written),
             **{kk: vv for kk, vv in (sigs.get(k.name.upper()) or {}).items() if vv is not None}}
        c.add("win.network.profile", None, f"{ntype or 'Network'} profile: {name}"
              + (f" (last connected {naive_iso(last)} local)" if last else ""), d,
              f"Microsoft\\Windows NT\\CurrentVersion\\NetworkList\\Profiles\\{k.name}")

    # ---- Windows Portable Devices (volume names of USB devices)
    wpd = h.root.get("Microsoft\\Windows Portable Devices\\Devices")
    for k in (wpd.subkeys() if wpd else []):
        fn = _s(k.val("FriendlyName"))
        m = re.search(r"(?i)USBSTOR#[^#]+#([^#]+)#", k.name)
        if not fn and not m:
            continue
        ser = m.group(1) if m else None
        if ser and re.search(r"&\d$", ser) and ser[1:2] != "&":
            ser = ser[:-2]
        c.add("win.mounted_device", k.last_written, f"Portable device: {fn or k.name}",
              {"kind": "portable_device", "friendly_name": fn, "device": k.name, "serial": ser},
              f"Microsoft\\Windows Portable Devices\\Devices\\{k.name}")

    _extra("tasks", "add_from_software", h, c)
    _extra("usbextra", "add_from_software", h, c)
    _extra("remote_access", "add_from_software", h, c)   # remote-access: TeamViewer ClientID / version


def _run_key(k: Optional[Key], base: str, c: Ctx) -> None:
    for v in (k.values() if k else []):
        cmd = _s(v.value)
        if not cmd:
            continue
        c.add("win.autorun", k.last_written, f"Autorun ({base.split(chr(92))[-1]}): {v.name} → {cmd[:160]}",
              {"name": v.name, "command": cmd, "run_key": base, "key_last_written": iso(k.last_written)},
              base, v.name)


# ======================================================================= SAM
ACB = {0x0001: "disabled", 0x0004: "password not required", 0x0010: "normal account", 0x0200: "password never expires",
       0x0400: "locked out"}


def parse_sam(h: Hive, c: Ctx) -> None:
    users = h.root.get("SAM\\Domains\\Account\\Users")
    if users is None:
        return
    created = {}
    names = users.subkey("Names")
    for k in (names.subkeys() if names else []):
        rv = k.value("")
        if rv is not None:
            created[rv.type] = (k.name, k.last_written)
    for k in users.subkeys():
        if not re.fullmatch(r"[0-9A-Fa-f]{8}", k.name):
            continue
        rid = int(k.name, 16)
        f = k.val("F")
        vv = k.val("V")
        d = {"rid": rid}
        if isinstance(vv, bytes) and len(vv) >= 0xCC:
            def vstr(i):
                o, n = struct.unpack_from("<II", vv, i)
                return vv[0xCC + o:0xCC + o + n].decode("utf-16-le", "replace") if n and 0xCC + o + n <= len(vv) else None
            d["username"] = vstr(0x0C)
            d["full_name"] = vstr(0x18)
            d["comment"] = vstr(0x24)
            d["user_comment"] = vstr(0x30)
            d["home_dir"] = vstr(0x48)
        if isinstance(f, bytes) and len(f) >= 0x44:
            d["last_login"] = iso(filetime(f[8:16]))
            d["password_last_set"] = iso(filetime(f[24:32]))
            d["account_expires"] = iso(filetime(f[32:40]))
            d["last_failed_login"] = iso(filetime(f[40:48]))
            acb = struct.unpack_from("<H", f, 56)[0]
            d["flags"] = [lbl for bit, lbl in ACB.items() if acb & bit]
            d["disabled"] = bool(acb & 1)
            d["failed_login_count"] = struct.unpack_from("<H", f, 64)[0]
            d["login_count"] = struct.unpack_from("<H", f, 66)[0]
        nm = created.get(rid)
        if nm:
            d.setdefault("username", nm[0])
            d["account_created"] = iso(nm[1])
            d["created_basis"] = "SAM Names key last written"
        d["kind"] = "local_account"
        d["source_hive"] = "SAM"
        ll = filetime(f[8:16]) if isinstance(f, bytes) and len(f) >= 16 else None
        title = f"Local account: {d.get('username') or rid} (RID {rid})"
        if d.get("login_count") is not None:
            title += f", {d['login_count']} logons"
        c.add("win.user", ll or (nm[1] if nm else None), title, {k2: v2 for k2, v2 in d.items() if v2 not in (None, "")},
              f"SAM\\Domains\\Account\\Users\\{k.name}")


# ======================================================================= NTUSER / UsrClass
def _rot13(s: str) -> str:
    return codecs.decode(s, "rot_13")


def parse_ntuser(h: Hive, c: Ctx) -> None:
    exp = "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer"
    root = h.root
    # RecentDocs
    rd = root.get(exp + "\\RecentDocs")
    if rd is not None:
        for sub in [rd] + list(rd.subkeys()):
            base = exp + "\\RecentDocs" + ("" if sub is rd else "\\" + sub.name)
            order = _mru_order(sub)
            for pos, n in enumerate(order):
                v = sub.value(n)
                if v is None or not isinstance(v.raw, bytes):
                    continue
                name = utf16z(v.raw)
                if not name:
                    continue
                c.add("win.mru", sub.last_written if pos == 0 else None, f"Recent document: {name}",
                      {"kind": "RecentDocs", "name": name, "extension": None if sub is rd else sub.name,
                       "mru_position": pos, "key_last_written": iso(sub.last_written),
                       "ts_basis": "key last written (most recent entry)" if pos == 0 else None},
                      base, n)
    # Open/Save + LastVisited MRU (Vista+ PIDL, XP strings)
    for base in (exp + "\\ComDlg32\\OpenSavePidlMRU", exp + "\\ComDlg32\\OpenSaveMRU"):
        k = root.get(base)
        for sub in (list(k.subkeys()) if k else []):
            order = _mru_order(sub)
            for pos, n in enumerate(order):
                v = sub.value(n)
                if v is None:
                    continue
                path = list_path(v.raw)[0] if isinstance(v.raw, bytes) else _s(v.value)
                if not path:
                    continue
                c.add("win.mru", sub.last_written if pos == 0 else None, f"Opened/saved via dialog: {path}",
                      {"kind": "OpenSaveMRU", "path": path, "extension": sub.name, "mru_position": pos,
                       "key_last_written": iso(sub.last_written)}, base + "\\" + sub.name, n)
    for base in (exp + "\\ComDlg32\\LastVisitedPidlMRU", exp + "\\ComDlg32\\LastVisitedMRU",
                 exp + "\\ComDlg32\\CIDSizeMRU"):
        k = root.get(base)
        if k is None:
            continue
        for pos, n in enumerate(_mru_order(k)):
            v = k.value(n)
            if v is None:
                continue
            if isinstance(v.raw, bytes) and v.type == 3:
                exe = utf16z(v.raw)
                off = len(exe) * 2 + 2
                path = list_path(v.raw, off)[0] if "CIDSize" not in base else ""
            else:
                s = _s(v.value) or ""
                exe, path = (s.split("\0")[0], "") if s else ("", "")
            if not exe:
                continue
            c.add("win.mru", k.last_written if pos == 0 else None,
                  f"Last folder used by {exe}" + (f": {path}" if path else ""),
                  {"kind": base.rsplit("\\", 1)[-1], "application": exe, "path": path or None, "mru_position": pos,
                   "key_last_written": iso(k.last_written)}, base, n)
    # TypedPaths / RunMRU / WordWheelQuery
    k = root.get(exp + "\\TypedPaths")
    for v in (k.values() if k else []):
        if _s(v.value):
            c.add("win.mru", k.last_written if v.name.lower() == "url1" else None, f"Typed in Explorer: {_s(v.value)}",
                  {"kind": "TypedPaths", "path": _s(v.value), "entry": v.name}, exp + "\\TypedPaths", v.name)
    k = root.get(exp + "\\RunMRU")
    if k is not None:
        for pos, n in enumerate(_mru_order(k)):
            cmd = _s(k.val(n))
            if cmd:
                cmd = cmd[:-2] if cmd.endswith("\\1") else cmd
                c.add("win.mru", k.last_written if pos == 0 else None, f"Run dialog: {cmd}",
                      {"kind": "RunMRU", "command": cmd, "mru_position": pos}, exp + "\\RunMRU", n)
    k = root.get(exp + "\\WordWheelQuery")
    if k is not None:
        for sub in [k] + list(k.subkeys()):
            for pos, n in enumerate(_mru_order(sub)):
                v = sub.value(n)
                if v is None or not isinstance(v.raw, bytes):
                    continue
                q = utf16z(v.raw)
                if q:
                    c.add("win.mru", sub.last_written if pos == 0 else None, f"Explorer search: {q}",
                          {"kind": "WordWheelQuery", "query": q, "mru_position": pos},
                          exp + "\\WordWheelQuery" + ("" if sub is k else "\\" + sub.name), n)
    # TypedURLs (+ TypedURLsTime)
    tu = root.get("Software\\Microsoft\\Internet Explorer\\TypedURLs")
    tt = _vals(root.get("Software\\Microsoft\\Internet Explorer\\TypedURLsTime"))
    for v in (tu.values() if tu else []):
        u = _s(v.value)
        if not u:
            continue
        t = filetime(tt[v.name]) if isinstance(tt.get(v.name), bytes) else None
        c.add("win.typed_url", t, f"Typed URL: {u}", {"kind": "TypedURLs", "url": u, "entry": v.name},
              "Software\\Microsoft\\Internet Explorer\\TypedURLs", v.name)
        if u.startswith(("http://", "https://")):
            c.ents.append(("url", u[:2048], u[:2048]))
    # UserAssist
    ua = root.get(exp + "\\UserAssist")
    for g in (ua.subkeys() if ua else []):
        ck = g.subkey("Count")
        for v in (ck.values() if ck else []):
            name = _rot13(v.name)
            raw = v.raw if isinstance(v.raw, bytes) else b""
            if name.startswith("UEME_") or not raw:
                continue
            runs = focus = focus_ms = None
            last = None
            if len(raw) >= 72:
                runs, focus, focus_ms = struct.unpack_from("<III", raw, 4)
                last = filetime(raw[60:68])
            elif len(raw) == 16:
                runs = struct.unpack_from("<I", raw, 4)[0]
                runs = runs - 5 if runs >= 5 else runs
                last = filetime(raw[8:16])
            path = expand_known(name)
            short = re.split(r"[\\/]", path)[-1]
            c.add("win.userassist", last, f"Program run (UserAssist): {short}" + (f", {runs}×" if runs else ""),
                  {"name": short, "path": path, "raw_name": v.name, "run_count": runs, "focus_count": focus,
                   "focus_time_ms": focus_ms, "last_run": iso(last), "guid": g.name},
                  f"{exp}\\UserAssist\\{g.name}\\Count", v.name)
    # MountPoints2
    mp = root.get(exp + "\\MountPoints2")
    for k in (mp.subkeys() if mp else []):
        nm = k.name
        kind = "volume" if nm.startswith("{") else ("network share" if nm.startswith("##") else "drive")
        disp = nm.replace("#", "\\") if nm.startswith("##") else nm
        c.add("win.mountpoint", k.last_written, f"Volume/share mounted by user: {disp}",
              {"mount_point": nm, "display": disp, "kind": kind,
               "volume_guid": nm.upper() if nm.startswith("{") else None, "key_last_written": iso(k.last_written)},
              f"{exp}\\MountPoints2\\{nm}")
    # Run keys (per user)
    for base in ("Software\\Microsoft\\Windows\\CurrentVersion\\Run", "Software\\Microsoft\\Windows\\CurrentVersion\\RunOnce"):
        _run_key(root.get(base), base, c)
    # ShellBags (XP / Vista: NTUSER)
    for base in ("Software\\Microsoft\\Windows\\Shell\\BagMRU", "Software\\Microsoft\\Windows\\ShellNoRoam\\BagMRU"):
        k = root.get(base)
        if k is not None:
            _bags(k, base, [], c, 0)
    _extra("remote_access", "add_from_ntuser", h, c)
    _extra("regextra", "add_from_ntuser", h, c)
    _extra("docmru", "add_from_ntuser", h, c)      # document-artifacts: WordPad/Paint/Acrobat/Foxit/Reading Locations
    _extra("media_mru", "add_from_ntuser", h, c)   # media-artifacts: WMP / MPC-HC / MPC-BE / PotPlayer / RealPlayer


def parse_usrclass(h: Hive, c: Ctx) -> None:
    for base in ("Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU",
                 "Wow6432Node\\Local Settings\\Software\\Microsoft\\Windows\\Shell\\BagMRU"):
        k = h.root.get(base)
        if k is not None:
            _bags(k, base, [], c, 0)


def _bags(k: Key, path: str, parts: list, c: Ctx, depth: int) -> None:
    if depth > 40:
        return
    subs = {s.name: s for s in k.subkeys()}
    order = _mru_order(k)
    first = order[0] if order else None
    for v in k.values():
        if not v.name.isdigit() or not isinstance(v.raw, bytes) or len(v.raw) < 3:
            continue
        n = struct.unpack_from("<H", v.raw, 0)[0]
        item = parse_item(v.raw[2:n] if 2 < n <= len(v.raw) else v.raw[2:])
        nparts = parts + [item.get("name") or ""]
        full = join_path(nparts)
        sub = subs.get(v.name)
        lw = sub.last_written if sub is not None else None
        basis = "BagMRU key last written (folder's subfolder list last updated)" if lw else None
        if lw is None and v.name == first:
            lw, basis = k.last_written, "parent BagMRU key last written (most recently used entry)"
        d = {"path": full, "item_kind": item.get("kind"), "bag_key_last_written": iso(lw),
             "modified_local": item.get("modified_local"), "created_local": item.get("created_local"),
             "accessed_local": item.get("accessed_local"), "mft_entry": item.get("mft_entry"),
             "mft_sequence": item.get("mft_sequence"), "node_slot": sub.val("NodeSlot") if sub is not None else None,
             "ts_basis": basis}
        c.add("win.shellbag", lw, f"Folder accessed (ShellBag): {full}", d, path + "\\" + v.name)
        if sub is not None:
            _bags(sub, path + "\\" + v.name, nparts, c, depth + 1)


# ======================================================================= Amcache
def parse_amcache(h: Hive, c: Ctx) -> None:
    iaf = h.root.get("Root\\InventoryApplicationFile")
    for k in (iaf.subkeys() if iaf else []):
        v = _vals(k)
        path = _s(v.get("LowerCaseLongPath"))
        fid = _s(v.get("FileId")) or ""
        sha1 = fid[4:] if len(fid) == 44 and fid.startswith("0000") else (fid or None)
        name = _s(v.get("Name")) or (re.split(r"[\\/]", path)[-1] if path else k.name)
        d = {"path": path, "name": name, "sha1": sha1, "publisher": _s(v.get("Publisher")),
             "version": _s(v.get("Version")), "product": _s(v.get("ProductName")), "size": v.get("Size"),
             "link_date": _s(v.get("LinkDate")), "program_id": _s(v.get("ProgramId")),
             "is_os_component": bool(v.get("IsOsComponent")) or None, "key_last_written": iso(k.last_written),
             "ts_basis": "key last written (first seen / inventory time; not proof of a specific run)"}
        c.add("win.amcache", k.last_written, f"Amcache: {name}" + (f" (SHA-1 {sha1})" if sha1 else ""), d,
              f"Root\\InventoryApplicationFile\\{k.name}")
    fk = h.root.get("Root\\File")
    for vol in (fk.subkeys() if fk else []):
        for k in vol.subkeys():
            v = _vals(k)
            path = _s(v.get("15"))
            fid = _s(v.get("101")) or ""
            sha1 = fid[4:] if len(fid) == 44 and fid.startswith("0000") else (fid or None)
            name = re.split(r"[\\/]", path)[-1] if path else k.name
            d = {"path": path, "name": name, "sha1": sha1, "product": _s(v.get("0")), "publisher": _s(v.get("1")),
                 "version": _s(v.get("5")), "size": v.get("6"), "volume_guid": vol.name,
                 "file_reference": k.name, "modified": iso(filetime(v["11"])) if isinstance(v.get("11"), int) else None,
                 "created": iso(filetime(v["12"])) if isinstance(v.get("12"), int) else None,
                 "key_last_written": iso(k.last_written),
                 "ts_basis": "key last written (first seen / inventory time; not proof of a specific run)"}
            c.add("win.amcache", k.last_written, f"Amcache: {name}" + (f" (SHA-1 {sha1})" if sha1 else ""), d,
                  f"Root\\File\\{vol.name}\\{k.name}")
    ia = h.root.get("Root\\InventoryApplication")
    for k in (ia.subkeys() if ia else []):
        v = _vals(k)
        name = _s(v.get("Name"))
        if not name:
            continue
        c.add("win.program.installed", k.last_written, f"Installed (Amcache): {name}",
              {"name": name, "version": _s(v.get("Version")), "publisher": _s(v.get("Publisher")),
               "install_date": _s(v.get("InstallDate")), "root_dir": _s(v.get("RootDirPath")),
               "source": "amcache", "key_last_written": iso(k.last_written)},
              f"Root\\InventoryApplication\\{k.name}")


# ======================================================================= entry
def parse(data: bytes, name: str, limit: int) -> dict:
    h = Hive(data)
    kind = hive_kind(h, name)
    user = None
    if kind in ("NTUSER", "USRCLASS"):
        m = re.search(r"(?i)(?:users|documents and settings)\\([^\\]+)\\", h.embedded_name or "")
        user = m.group(1) if m else None
    c = Ctx(kind, limit, user)
    fn = {"SYSTEM": parse_system, "SOFTWARE": parse_software, "SAM": parse_sam, "NTUSER": parse_ntuser,
          "USRCLASS": parse_usrclass, "AMCACHE": parse_amcache}.get(kind)
    if fn:
        fn(h, c)
    meta = {"windows_artifact": "registry", "hive_type": kind, "hive_embedded_name": h.embedded_name or None,
            "hive_last_written": iso(h.last_written), "hive_dirty": h.dirty or None, **c.meta}
    if user:
        meta["hive_user"] = user
    if h.dirty:
        meta["support_note"] = ("Registry hive is 'dirty' (unflushed changes): transaction logs (.LOG1/.LOG2) were not "
                                "applied, so the most recent changes may be missing.")
    if c.arts.dropped:
        meta["artifacts_dropped"] = c.arts.dropped
    head = [f"Windows registry hive ({kind})" + (f" of user {user}" if user else ""),
            f"Embedded name: {h.embedded_name}" if h.embedded_name else ""]
    text = "\n".join([x for x in head if x] + c.lines)
    if kind in ("OTHER", "SECURITY") or len(c.lines) < 50:
        text += "\n\n" + _dump(h, 20000)
    return {"artifacts": c.arts.items, "text": text, "meta": meta, "entities": c.ents}


def _dump(h: Hive, max_lines: int) -> str:
    """Searchable listing of key paths and string values (generic hives, small hives)."""
    out = []
    for p, k in h.root.walk():
        out.append(p)
        for v in k.values():
            if v.type in (1, 2, 7):
                s = v.text()
                if s:
                    out.append(f"  {v.name or '(default)'} = {s[:300]}")
        if len(out) >= max_lines:
            out.append("… (listing truncated)")
            break
    return "\n".join(out)
