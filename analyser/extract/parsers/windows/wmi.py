"""WMI persistence in the CIM repository (Windows\\System32\\wbem\\Repository\\OBJECTS.DATA) - BEST EFFORT.

This is NOT a CIM repository parser (no index.btr / mapping-file page resolution). The method is the one used by
public tools such as PyWMIPersistenceFinder: search the raw OBJECTS.DATA bytes (ASCII and UTF-16LE) for
  * __FilterToConsumerBinding references  'CommandLineEventConsumer.Name="X"' + '__EventFilter.Name="Y"'
  * consumer instances (CommandLine / ActiveScript / NTEventLog / LogFile / SMTP EventConsumer) -> the printable
    strings that follow the class name (name, command line template / script text)
  * event filter queries ('SELECT * FROM __InstanceModificationEvent ...')
Deleted / unallocated pages are searched too (the whole file), so a result may be a remnant. Microsoft's default
consumers (BVTConsumer, SCM Event Log Consumer) are flagged ``known_default``. Results are investigative leads to
confirm with a CIM-aware tool; each artifact records the byte offset it came from.
"""
from __future__ import annotations

import re
from ._common import Capped, art

SRC = "wmi"
CHUNK = 16 * 1024 * 1024
OVERLAP = 64 * 1024
MAX_READ = 1024 * 1024 * 1024
CONSUMERS = ("CommandLineEventConsumer", "ActiveScriptEventConsumer", "NTEventLogEventConsumer",
             "LogFileEventConsumer", "SMTPEventConsumer")
DEFAULTS = {"bvtconsumer", "scm event log consumer", "bvtfilter", "scm event log filter"}
_BIND = re.compile(r'(\w*EventConsumer)\.Name="([^"]{1,256})"')
_FILT = re.compile(r'__EventFilter\.Name="([^"]{1,256})"')
_QUERY = re.compile(r"(SELECT\s+\*\s+FROM\s+__?\w+(?:Event)?\w*[^\x00\r\n]{0,600})", re.I)
_STR = re.compile(rb"[\x20-\x7e]{3,}")


def is_objects_data(name: str) -> bool:
    return name.lower() == "objects.data"


def _strings_after(buf: bytes, pos: int, n: int = 24, span: int = 4096) -> list[str]:
    return [m.group(0).decode("ascii", "replace") for m in _STR.finditer(buf, pos, min(len(buf), pos + span))][:n]


def _texts(chunk: bytes):
    """ASCII view + two UTF-16LE alignments (as text, offsets approximate for UTF-16)."""
    yield chunk.decode("latin-1"), 1, 0
    for a in (0, 1):
        yield chunk[a:].decode("utf-16-le", "ignore"), 2, a


def scan(opener, name: str, size: int, limit: int) -> dict:
    arts = Capped(limit)
    bindings: dict = {}
    consumers: dict = {}
    queries: dict = {}
    base = 0
    with opener() as f:
        prev = b""
        while base < MAX_READ:
            data = f.read(CHUNK)
            if not data:
                break
            buf = prev + data
            start = base - len(prev)
            for txt, width, align in _texts(buf):
                for m in re.finditer(r"__FilterToConsumerBinding", txt):
                    win = txt[m.start(): m.start() + 4096].replace("\x00", "")   # mixed ASCII / UTF-16 records
                    c = _BIND.search(win)
                    fl = _FILT.search(win)
                    if c and fl:
                        bindings.setdefault((c.group(1), c.group(2), fl.group(1)),
                                            start + align + m.start() * width)
                for m in _QUERY.finditer(txt):
                    q = m.group(1).strip()
                    if "__" in q:
                        queries.setdefault(q[:600], start + align + m.start() * width)
            for ctype in CONSUMERS:
                for m in re.finditer(ctype.encode(), buf):
                    strs = _strings_after(buf, m.end())
                    strs = [s for s in strs if s not in CONSUMERS and not s.startswith("__")]
                    if not strs:
                        continue
                    key = (ctype, tuple(strs[:3]))
                    consumers.setdefault(key, (start + m.start(), strs))
            prev = buf[-OVERLAP:]
            base += len(data)
    names = {c: (ct, f) for (ct, c, f) in bindings}
    for (ctype, cname, fname), off in sorted(bindings.items(), key=lambda kv: kv[1]):
        default = cname.lower() in DEFAULTS or fname.lower() in DEFAULTS
        arts.add(art("win.wmi", None, f"WMI binding: {fname} → {ctype} '{cname}'" + (" (Windows default)" if default
                                                                                       else ""),
                     {"kind": "binding", "consumer_type": ctype, "consumer": cname, "filter": fname,
                      "offset": off, "known_default": default or None, "method": "string search (best effort)"},
                     f"wmi:{name}:binding@{off}", SRC))
    for (ctype, _k), (off, strs) in sorted(consumers.items(), key=lambda kv: kv[1][0]):
        cname = next((s for s in strs if s in names), strs[0])
        cmd = next((s for s in strs if re.search(r"(?i)\.exe|cmd|powershell|wscript|cscript|mshta|rundll32|"
                                                 r"regsvr32|https?://|\\\\|createobject|\.(vbs|js|ps1|bat)\b", s)),
                   None)
        default = cname.lower() in DEFAULTS
        arts.add(art("win.wmi", None, f"WMI {ctype}: {cname}" + (f" → {cmd[:200]}" if cmd else "")
                     + (" (Windows default)" if default else ""),
                     {"kind": "consumer", "consumer_type": ctype, "consumer": cname, "command": cmd,
                      "strings": strs[:20], "offset": off, "bound": cname in names or None,
                      "known_default": default or None, "method": "string search (best effort)"},
                     f"wmi:{name}:consumer@{off}", SRC))
    for q, off in sorted(queries.items(), key=lambda kv: kv[1])[:500]:
        arts.add(art("win.wmi", None, f"WMI event filter query: {q[:200]}",
                     {"kind": "filter_query", "query": q, "offset": off, "method": "string search (best effort)"},
                     f"wmi:{name}:query@{off}", SRC))
    lines = [a["title"] for a in arts.items]
    return {"artifacts": arts.items, "text": "WMI repository (OBJECTS.DATA) - persistence search\n" + "\n".join(lines),
            "meta": {"windows_artifact": "wmi_objects", "support_level": "partial",
                     "wmi_bindings": len(bindings), "wmi_consumers": len(consumers), "wmi_filter_queries": len(queries),
                     "support_note": "WMI CIM repository searched for event consumers / filters / bindings by string "
                                     "matching (best effort; includes remnants in unallocated pages)."}}
