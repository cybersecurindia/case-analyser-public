"""Registry gap-fillers (os-artifacts): Bluetooth devices (SYSTEM BTHPORT) and Microsoft Office MRU / Trusted Records
(NTUSER.DAT).

  * SYSTEM\\ControlSet00N\\Services\\BTHPORT\\Parameters\\Devices\\<MAC>: Name (UTF-8 bytes), LastSeen / LastConnected
    (FILETIME, UTC; not present on every Windows version) -> ``device.bluetooth`` (key last written when no value).
  * NTUSER Software\\Microsoft\\Office\\<ver>\\<App>\\{File MRU, Place MRU, User MRU\\<id>\\File MRU}: 'Item N' =
    '[F00000000][T01D9A1B2C3D4E5F6][O00000000]*C:\\path' where T is the last-opened FILETIME (hex, UTC) ->
    ``win.mru`` kind OfficeMRU.
  * NTUSER Software\\Microsoft\\Office\\<ver>\\<App>\\Security\\Trusted Documents\\TrustRecords: value name = document
    path; first 8 bytes = FILETIME when the user clicked 'Enable Content' / 'Enable Editing'; last DWORD
    0x7FFFFFFF = macros enabled -> ``win.mru`` kind TrustRecords.
"""
from __future__ import annotations

import re
import struct

from ._common import filetime, iso


def add_from_system(h, c) -> None:
    for cs in h.root.subkeys():
        if not re.match(r"(?i)controlset\d{3}$", cs.name):
            continue
        devs = cs.get("Services\\BTHPORT\\Parameters\\Devices")
        for k in (devs.subkeys() if devs else []):
            raw = k.val("Name")
            name = raw.split(b"\0", 1)[0].decode("utf-8", "replace") if isinstance(raw, bytes) else \
                (raw if isinstance(raw, str) else None)
            mac = ":".join(k.name[i:i + 2] for i in range(0, 12, 2)).upper() if re.fullmatch(r"[0-9a-fA-F]{12}",
                                                                                             k.name) else k.name
            seen = filetime(k.val("LastSeen")) if isinstance(k.val("LastSeen"), int) else None
            conn = filetime(k.val("LastConnected")) if isinstance(k.val("LastConnected"), int) else None
            ts = conn or seen or k.last_written
            c.add("device.bluetooth", ts, f"Bluetooth device paired: {name or mac} ({mac})",
                  {"name": name, "mac": mac, "last_seen": iso(seen), "last_connected": iso(conn),
                   "key_last_written": iso(k.last_written), "control_set": cs.name, "platform": "windows",
                   "ts_basis": "LastConnected" if conn else ("LastSeen" if seen else "key last written")},
                  f"{cs.name}\\Services\\BTHPORT\\Parameters\\Devices\\{k.name}")
        break   # first control set only (others are usually copies)


_ITEM = re.compile(r"^\[F([0-9A-F]{8})\]\[T([0-9A-F]{16})\](?:\[O([0-9A-F]{8})\])?\*(.*)$", re.I)


def add_from_ntuser(h, c) -> None:
    office = h.root.get("Software\\Microsoft\\Office")
    for ver in (office.subkeys() if office else []):
        if not re.match(r"^\d+\.\d+$", ver.name):
            continue
        for app in ver.subkeys():
            bases = [("File MRU", app.subkey("File MRU")), ("Place MRU", app.subkey("Place MRU"))]
            um = app.subkey("User MRU")
            for ident in (um.subkeys() if um else []):
                bases += [("File MRU", ident.subkey("File MRU")), ("Place MRU", ident.subkey("Place MRU"))]
            for kind, k in bases:
                for v in (k.values() if k else []):
                    m = _ITEM.match(v.value) if isinstance(v.value, str) else None
                    if not m:
                        continue
                    t = filetime(int(m.group(2), 16))
                    path = m.group(4)
                    c.add("win.mru", t, f"Office {app.name} {kind.lower()}: {path}",
                          {"kind": "OfficeMRU", "application": app.name, "office_version": ver.name, "list": kind,
                           "path": path, "entry": v.name, "ts_basis": "last opened (FILETIME in the MRU item, UTC)"},
                          f"Software\\Microsoft\\Office\\{ver.name}\\{app.name}\\...\\{kind}", v.name)
            tr = app.get("Security\\Trusted Documents\\TrustRecords")
            for v in (tr.values() if tr else []):
                raw = v.raw if isinstance(v.raw, bytes) else b""
                if len(raw) < 8:
                    continue
                t = filetime(raw[:8])
                macros = len(raw) >= 4 and struct.unpack_from("<I", raw, len(raw) - 4)[0] == 0x7FFFFFFF
                c.add("win.mru", t, f"Office trusted document ({app.name}): {v.name}"
                      + (" [macros enabled]" if macros else ""),
                      {"kind": "TrustRecords", "application": app.name, "office_version": ver.name, "path": v.name,
                       "macros_enabled": macros or None,
                       "ts_basis": "time the user trusted the document (Enable Content / Editing), UTC"},
                      f"Software\\Microsoft\\Office\\{ver.name}\\{app.name}\\Security\\Trusted Documents\\TrustRecords",
                      v.name)
