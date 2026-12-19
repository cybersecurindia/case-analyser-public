"""Media-player history in NTUSER.DAT (media-artifacts; docs/validation/media-artifacts.md) -> ``media.played``.

  Windows Media Player  Software\\Microsoft\\MediaPlayer\\Player\\RecentFileList  File0..N (File0 = most recent)
                        Software\\Microsoft\\MediaPlayer\\Player\\RecentURLList   URL0..N
  MPC-HC                Software\\MPC-HC\\MPC-HC\\Recent File List  File1..N  (Software\\Gabest\\Media Player Classic
                        for old builds); MediaHistory\\<hash>: Filename, LastOpened, FilePosition (1.9.x, best effort)
  MPC-BE                Software\\MPC-BE\\Recent File List  File1..N
  PotPlayer             Software\\DAUM\\PotPlayer*\\RememberFiles / Playlist  (best effort: values that are paths / URLs)
  RealPlayer            Software\\RealNetworks\\RealPlayer\\<ver>\\Preferences\\MostRecentClips<N>  (default value)
Times: only the MRU KEY's last-written time is known, and it belongs to the most recent entry (position 1) only;
every other entry carries no time. LastOpened (MPC-HC media history) is used when it parses as a FILETIME.
"""
from __future__ import annotations

import re

from ._common import filetime, iso

T = "media.played"


def _str(v):
    if isinstance(v, bytes):
        try:
            v = v.decode("utf-16-le").split("\x00")[0]
        except UnicodeDecodeError:
            return None
    return v.strip() if isinstance(v, str) and v.strip() else None


def _mru(c, k, path: str, player: str, prefix: str, start: int) -> None:
    vals = []
    for v in k.values():
        m = re.fullmatch(rf"{prefix}(\d+)", v.name, re.I)
        s = _str(v.value)
        if m and s:
            vals.append((int(m.group(1)), v.name, s))
    vals.sort()
    for pos, (n, vname, target) in enumerate(vals, 1):
        first = n == start or pos == 1
        ts = k.last_written if first else None
        c.add(T, ts, f"{player}: {target}",
              {"player": player, "target": target, "mru_position": pos, "mru_value": vname,
               "key_last_written": iso(k.last_written),
               "time_basis": "MRU key last written (applies to the most recent entry only)" if first else None,
               "source": "registry"},
              path, vname)


def add_from_ntuser(h, c) -> None:
    root = h.root
    for base, player, prefix, start in (
            ("Software\\Microsoft\\MediaPlayer\\Player\\RecentFileList", "Windows Media Player", "File", 0),
            ("Software\\Microsoft\\MediaPlayer\\Player\\RecentURLList", "Windows Media Player", "URL", 0),
            ("Software\\MPC-HC\\MPC-HC\\Recent File List", "MPC-HC", "File", 1),
            ("Software\\Gabest\\Media Player Classic\\Recent File List", "MPC-HC", "File", 1),
            ("Software\\MPC-BE\\Recent File List", "MPC-BE", "File", 1)):
        k = root.get(base)
        if k is not None:
            _mru(c, k, base, player, prefix, start)
    hist = root.get("Software\\MPC-HC\\MPC-HC\\MediaHistory")
    for sk in (hist.subkeys() if hist else []):
        fn = _str(sk.val("Filename"))
        if not fn:
            continue
        lo = sk.val("LastOpened")
        ts = filetime(lo) if isinstance(lo, (int, bytes)) else None
        if ts is None and isinstance(lo, str) and lo.isdigit():
            ts = filetime(int(lo))
        c.add(T, ts or sk.last_written, f"MPC-HC: {fn}",
              {"player": "MPC-HC", "target": fn, "file_position": sk.val("FilePosition"),
               "last_opened": iso(ts), "key_last_written": iso(sk.last_written),
               "time_basis": "LastOpened (FILETIME, UTC)" if ts else "history key last written", "source": "registry"},
              f"Software\\MPC-HC\\MPC-HC\\MediaHistory\\{sk.name}")
    daum = root.get("Software\\DAUM")
    for app in (daum.subkeys() if daum else []):
        if not app.name.lower().startswith("potplayer"):
            continue
        for sub in ("RememberFiles", "Playlist", "RecentFiles"):
            k = app.subkey(sub)
            for v in (k.values() if k else []):
                for cand in (_str(v.value) if not isinstance(v.value, int) else None, v.name):
                    cand = (cand or "").split("*")[0]
                    if re.match(r"^([A-Za-z]:\\|\\\\|[a-z]+://)", cand):
                        c.add(T, None, f"PotPlayer: {cand}",
                              {"player": "PotPlayer", "target": cand, "entry": v.name, "list": sub,
                               "key_last_written": iso(k.last_written), "support": "best effort",
                               "source": "registry"},
                              f"Software\\DAUM\\{app.name}\\{sub}", v.name)
                        break
    rn = root.get("Software\\RealNetworks\\RealPlayer")
    for ver in (rn.subkeys() if rn else []):
        prefs = ver.subkey("Preferences")
        for sk in (prefs.subkeys() if prefs else []):
            m = re.fullmatch(r"MostRecentClips(\d+)", sk.name, re.I)
            target = _str(sk.val("")) if m else None
            if not target:
                continue
            n = int(m.group(1))
            c.add(T, sk.last_written if n == 1 else None, f"RealPlayer: {target}",
                  {"player": "RealPlayer", "target": target, "mru_position": n,
                   "key_last_written": iso(sk.last_written), "support": "best effort",
                   "time_basis": "key last written (most recent clip only)" if n == 1 else None, "source": "registry"},
                  f"Software\\RealNetworks\\RealPlayer\\{ver.name}\\Preferences\\{sk.name}")
