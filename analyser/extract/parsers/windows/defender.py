"""Microsoft Defender: MPLog (ProgramData\\Microsoft\\Windows Defender\\Support\\MPLog-*.log) and Detection History
files (ProgramData\\Microsoft\\Windows Defender\\Scans\\History\\Service\\DetectionHistory\\<nn>\\<GUID>).

Event-log detections (Microsoft-Windows-Windows Defender/Operational 1116 / 1117 / 5001 / 5007 ...) are curated by
evtx.py (category 'defender'); this module adds the two file sources:

  * MPLog (UTF-16LE text): DETECTIONEVENT lines -> detections; 'SDN:Issuing SDN query' lines -> file + SHA-1/SHA-256
    seen by the cloud lookup; 'ProcessImageName:' performance lines -> processes Defender saw running (aggregated per
    image: count, first/last line time); exclusion / real-time-protection changes. ISO-8601 'Z' times are UTC.
  * Detection History (binary, undocumented): best-effort extraction of the UTF-16 strings - threat name, resources
    (file:_ / process:_ / regkey:_ ...), user, process. No time is decoded from the blob (the file's own creation
    time in the file system is the detection time to use; see docs/validation/os-artifacts.md).
Every line / string is also indexed as item text.
"""
from __future__ import annotations

import collections
import datetime as _dt
import re
from typing import Optional

from ._common import Capped, art, iso

SRC = "defender"
_TS = re.compile(r"^\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z\s+(.*)$")
_DET = re.compile(r"DETECTION(?:EVENT|_ADD)?\s+(\S+)\s+(\S+)\s*(.*)", re.I)
_SDN = re.compile(r"SDN:Issuing SDN query for (.+?)\s+\((.*?)\)\s+\(sha1=([0-9a-fA-F]{40}),\s*sha2=([0-9a-fA-F]{64})\)")
_PROC = re.compile(r"ProcessImageName:\s*([^,]+),")
_THREAT = re.compile(r"\b(?:Trojan|Backdoor|HackTool|Exploit|Ransom|Virus|Worm|PUA|PUADlManager|PUABundler|"
                     r"TrojanDownloader|TrojanDropper|TrojanSpy|Behavior|Spyware|VirTool|Adware|Program|SoftwareBundler|"
                     r"Rogue|Misleading|Tool|Monitoring|RemoteAccess|BrowserModifier|App|DDoS|Constructor|"
                     r"PWS|Dialer|TrojanClicker|TrojanProxy|TrojanNotifier|MonitoringTool|Joke|SettingsModifier)"
                     r":[A-Za-z0-9]+/[\w.!#@-]+")
_CFG = re.compile(r"(exclusion|DisableRealtimeMonitoring|real-?time protection|tamper protection|"
                  r"Antimalware.*(disabled|stopped))", re.I)


def _ts(s: str) -> Optional[float]:
    try:
        return _dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=_dt.timezone.utc).timestamp()
    except ValueError:
        return None


def is_mplog(name: str, head: bytes) -> bool:
    low = name.lower()
    return low.startswith("mplog") and low.endswith((".log", ".bak")) or \
        ("mpdetection" in low and low.endswith(".log"))


def mplog(text: str, name: str, limit: int) -> dict:
    arts = Capped(limit)
    procs: dict = collections.OrderedDict()
    n_det = n_sdn = n_cfg = 0
    for i, line in enumerate(text.splitlines()):
        m = _TS.match(line)
        ts = _ts(m.group(1)) if m else None
        body = m.group(2) if m else line.strip()
        if not body:
            continue
        loc = f"mplog:{name}:{i + 1}"
        d = _DET.search(body)
        if d and ("DETECTION" in body.upper()):
            src, threat, res = d.groups()
            if not _THREAT.search(threat) and _THREAT.search(body):
                threat = _THREAT.search(body).group(0)
            arts.add(art("win.defender", ts, f"Defender detection: {threat} ({src})" + (f" — {res[:200]}" if res else ""),
                         {"kind": "detection", "threat": threat, "detection_source": src, "resources": res[:4000],
                          "line": i + 1, "log": name, "ts_basis": "MPLog line time (UTC)"}, loc, SRC))
            n_det += 1
            continue
        s = _SDN.search(body)
        if s:
            arts.add(art("win.defender", ts, f"Defender cloud lookup (SDN): {s.group(1)}",
                         {"kind": "sdn_query", "path": s.group(1), "sha1": s.group(3).lower(),
                          "sha256": s.group(4).lower(), "line": i + 1, "log": name,
                          "ts_basis": "MPLog line time (UTC)"}, loc, SRC))
            n_sdn += 1
            continue
        p = _PROC.search(body)
        if p:
            img = p.group(1).strip()
            e = procs.setdefault(img.lower(), {"image": img, "count": 0, "first": ts, "last": ts, "line": i + 1})
            e["count"] += 1
            if ts is not None:
                e["first"] = ts if e["first"] is None else min(e["first"], ts)
                e["last"] = ts if e["last"] is None else max(e["last"], ts)
            continue
        if _CFG.search(body):
            arts.add(art("win.defender", ts, f"Defender configuration / protection state: {body[:200]}",
                         {"kind": "config", "message": body[:2000], "line": i + 1, "log": name,
                          "ts_basis": "MPLog line time (UTC)"}, loc, SRC))
            n_cfg += 1
    for e in procs.values():
        arts.add(art("win.defender", e["first"],
                     f"Process seen by Defender: {e['image']} ({e['count']} performance record(s))",
                     {"kind": "process_seen", "image": e["image"], "records": e["count"], "first": iso(e["first"]),
                      "last": iso(e["last"]), "log": name, "first_line": e["line"],
                      "ts_basis": "earliest MPLog performance record naming the image (UTC); evidence the process "
                                  "ran, not of when it started"}, f"mplog:{name}:proc:{e['image'].lower()}", SRC))
    meta = {"windows_artifact": "defender_mplog", "defender_detections": n_det, "defender_sdn_queries": n_sdn,
            "defender_processes_seen": len(procs), "defender_config_lines": n_cfg}
    if arts.dropped:
        meta["artifacts_dropped"] = arts.dropped
    return {"artifacts": arts.items, "text": text, "meta": meta}


def _u16_strings(b: bytes, minlen: int = 4) -> list[str]:
    out = []
    for m in re.finditer(rb"(?:[\x20-\x7e\xa0-\xff][\x00]){%d,}" % minlen, b):
        out.append(m.group(0).decode("utf-16-le", "replace"))
    return out


def is_detection_history(path: str, head: bytes) -> bool:
    p = (path or "").replace("\\", "/").lower()
    return "/detectionhistory/" in p and len(head) > 64


def detection_history(data: bytes, name: str) -> Optional[dict]:
    strs = _u16_strings(data)
    if not strs:
        return None
    threat = next((m.group(0) for s in strs for m in [_THREAT.search(s)] if m), None)
    res = [s for s in strs if re.match(r"^(file|containerfile|process|regkey|regkeyvalue|service|startup|"
                                        r"behavior|amsi|webfile|folder):_", s, re.I)]
    users = [s for s in strs if re.match(r"^[\w.-]+\\[\w.$ -]+$", s)]
    exes = [s for s in strs if re.search(r"\.(exe|dll|ps1|bat|cmd|js|vbs)$", s, re.I) and s not in res]
    d = {"kind": "detection_history", "threat": threat, "resources": res[:50], "users": users[:5],
         "processes": exes[:10], "strings": len(strs),
         "ts_basis": "none decoded - use the Detection History file's creation time (file system)",
         "method": "best-effort UTF-16 string extraction (undocumented binary format)"}
    title = f"Defender detection history: {threat or 'unknown threat'}" + (f" — {res[0][:200]}" if res else "")
    return {"artifacts": [art("win.defender", None, title, d, f"detectionhistory:{name}", SRC)],
            "text": title + "\n" + "\n".join(strs[:5000]),
            "meta": {"windows_artifact": "defender_detection_history",
                     "support_level": "partial",
                     "support_note": "Defender Detection History file: undocumented format; strings extracted "
                                     "(threat, resources, user) best effort."}}
