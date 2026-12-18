"""USB device history beyond the SYSTEM hive: setupapi.dev.log / setupapi.log and the SOFTWARE hive's EMDMgmt key.

  * setupapi.dev.log (Windows\\INF): every '>>>  [Device Install ...]' section names the device instance (USBSTOR /
    USB VID&PID / WPDBUSENUM / STORAGE\\Volume) and its '>>>  Section start yyyy/mm/dd hh:mm:ss.mmm' line is the
    FIRST INSTALL time in LOCAL time (kept as ``first_install_local``; converted only by the examiner / Windows
    feature with the SYSTEM hive's zone).
  * EMDMgmt (ReadyBoost device evaluation, SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\EMDMgmt): one subkey per
    storage volume seen - device class + serial + VOLUME LABEL + VOLUME SERIAL NUMBER (decimal in the key name, shown
    as hex like 'vol' / 'dir' print it). Links a USB serial to the volume serial found in LNK files.
"""
from __future__ import annotations

import re
from typing import Optional

from ._common import Capped, art, iso

SRC = "usb"
_SEC = re.compile(r"^>>>\s+\[(Device Install[^\]]*?|Setup[^\]]*?)\s+-\s+(.+?)\]\s*$")
_START = re.compile(r"^>>>\s+Section start (\d{4})/(\d\d)/(\d\d) (\d\d:\d\d:\d\d)")
_USBSTOR = re.compile(r"(?i)USBSTOR[#\\]([^#\\]+?)&Ven_([^&#\\]*)&Prod_([^&#\\]*)(?:&Rev_([^#\\]*))?[#\\]([^#\\}\]]+)")
_VIDPID = re.compile(r"(?i)USB[#\\]VID_([0-9A-F]{4})&PID_([0-9A-F]{4})[#\\]([^#\\}\]]+)")


def is_setupapi(name: str, head: bytes) -> bool:
    low = name.lower()
    return low.startswith("setupapi") and low.endswith(".log") and (b">>>  [" in head or b"[Device Install" in head
                                                                     or b"Section start" in head or len(head) < 64)


def _serial(s: str) -> str:
    return s[:-2] if re.search(r"&\d$", s) and s[1:2] != "&" else s


def setupapi(text: str, name: str, limit: int) -> dict:
    arts = Capped(limit)
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _SEC.match(line)
        if not m:
            continue
        kind, inst = m.group(1), m.group(2).strip()
        start = None
        for j in range(i + 1, min(i + 4, len(lines))):
            s = _START.match(lines[j])
            if s:
                start = f"{s.group(1)}-{s.group(2)}-{s.group(3)} {s.group(4)}"
                break
        u = _USBSTOR.search(inst)
        v = _VIDPID.search(inst)
        if not u and not v:
            continue
        d = {"kind": "device_install", "section": kind, "instance": inst, "first_install_local": start,
             "local_time_fields": ["first_install_local"] if start else None, "line": i + 1, "log": name}
        if u:
            d.update(bus="USBSTOR", device_class=u.group(1), vendor=u.group(2).replace("_", " ") or None,
                     product=u.group(3).replace("_", " ") or None, revision=u.group(4), serial=_serial(u.group(5)))
        else:
            d.update(bus="USB", vid=v.group(1).upper(), pid=v.group(2).upper(), serial=_serial(v.group(3)))
        name_ = " ".join(x for x in (d.get("vendor"), d.get("product")) if x) or \
            (f"VID_{d.get('vid')} PID_{d.get('pid')}" if d.get("vid") else "device")
        arts.add(art("win.setupapi", None, f"Device first installed (setupapi): {name_} serial {d['serial']}"
                     + (f" at {start} local" if start else ""), d, f"setupapi:{name}:{i + 1}", SRC))
    return {"artifacts": arts.items, "text": text,
            "meta": {"windows_artifact": "setupapi", "setupapi_device_installs": len(arts.items)}}


def _emd(name: str) -> Optional[dict]:
    m = re.match(r"(?i)^_\?\?_USBSTOR#([^#]+?)&Ven_([^&#]*)&Prod_([^&#]*)(?:&Rev_([^#]*))?#([^#]+)#\{[^}]+\}(.*)$", name)
    if not m:
        m2 = re.match(r"(?i)^_\?\?_[^#]+#[^#]+#([^#]+)#\{[^}]+\}(.*)$", name)
        if not m2:
            return None
        d = {"serial": _serial(m2.group(1)), "tail": m2.group(2)}
    else:
        d = {"device_class": m.group(1), "vendor": m.group(2).replace("_", " ") or None,
             "product": m.group(3).replace("_", " ") or None, "revision": m.group(4), "serial": _serial(m.group(5)),
             "tail": m.group(6)}
    tail = d.pop("tail")
    t = re.match(r"^(.*?)_?(\d+)$", tail)
    if t:
        d["volume_label"] = t.group(1) or None
        try:
            d["volume_serial"] = "%04X-%04X" % divmod(int(t.group(2)) & 0xFFFFFFFF, 0x10000)
            d["volume_serial_decimal"] = int(t.group(2))
        except ValueError:
            pass
    return d


def add_from_software(h, c) -> None:
    base = "Microsoft\\Windows NT\\CurrentVersion\\EMDMgmt"
    k = h.root.get(base)
    for s in (k.subkeys() if k else []):
        d = _emd(s.name)
        if not d:
            continue
        d.update({"kind": "emdmgmt", "device": s.name, "key_last_written": iso(s.last_written),
                  "ts_basis": "key last written"})
        label = d.get("volume_label") or "?"
        c.add("win.mounted_device", s.last_written,
              f"Volume seen (EMDMgmt): label {label}, volume serial {d.get('volume_serial') or '?'}, device serial "
              f"{d.get('serial')}", d, f"{base}\\{s.name}")
