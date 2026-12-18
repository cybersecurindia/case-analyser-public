"""PowerShell PSReadLine console history (…\\AppData\\Roaming\\Microsoft\\Windows\\PowerShell\\PSReadLine\\
ConsoleHost_history.txt; also Visual Studio Code Host_history.txt variants).

One ``win.powershell_history`` artifact per command (multi-line commands joined; PSReadLine continues a line with a
trailing backtick). The file stores NO per-command time: ts is None; the item's own modification time is the time
of the LAST command written (file-system metadata, shown on the item). Commands are kept in order (``index``).
Script-block logging (EVTX 4104) is curated by evtx.py.
"""
from __future__ import annotations

import re

from ._common import Capped, art

SRC = "powershell"
SUSPICIOUS = re.compile(r"(?i)(-enc(odedcommand)?\s|invoke-expression|\biex\b|downloadstring|downloadfile|"
                        r"invoke-webrequest|\biwr\b|start-bitstransfer|net\.webclient|frombase64string|"
                        r"set-mppreference|add-mppreference|-executionpolicy\s+bypass|mimikatz|invoke-mimikatz|"
                        r"new-object\s+system\.net|compress-archive|remove-item.*-recurse|clear-eventlog|"
                        r"wevtutil\s+cl|vssadmin|bcdedit)")


def is_ps_history(name: str) -> bool:
    low = name.lower()
    return low.endswith("host_history.txt")


def parse(text: str, name: str, limit: int, user: str | None = None) -> dict:
    arts = Capped(limit)
    cmds, cur = [], []
    for line in text.splitlines():
        cur.append(line)
        if line.endswith("`"):
            continue
        cmds.append("\n".join(cur))
        cur = []
    if cur:
        cmds.append("\n".join(cur))
    n_susp = 0
    for i, cmd in enumerate(c for c in cmds if c.strip()):
        flag = bool(SUSPICIOUS.search(cmd))
        n_susp += flag
        arts.add(art("win.powershell_history", None, f"PowerShell command #{i + 1}: {' '.join(cmd.split())[:200]}",
                     {"command": cmd[:8000], "index": i + 1, "user": user, "history_file": name,
                      "suspicious_pattern": flag or None,
                      "note": "no per-command time is recorded; file modification time = last command"},
                     f"pshistory:{name}:{i + 1}", SRC))
    meta = {"windows_artifact": "powershell_history", "powershell_commands": len(arts.items),
            "powershell_suspicious_patterns": n_susp or None}
    if n_susp:
        meta["powershell_suspicious_basis"] = ("keyword heuristic (encoded commands, download cradles, Defender "
                                               "preference changes, log clearing ...) - an investigative aid, not a "
                                               "finding")
    return {"artifacts": arts.items, "text": text, "meta": meta}
