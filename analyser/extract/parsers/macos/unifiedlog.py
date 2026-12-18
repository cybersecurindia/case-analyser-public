"""macOS Unified Logs.

1. EXPORTS of ``log show`` (fully parsed; the recommended path for court work because Apple's own tool rendered the
   messages): ``--style json`` (array), ``--style ndjson`` (one object per line) and the default text style
   ('Timestamp  Thread  Type  Activity  PID  TTL  Message'). Timestamps carry a UTC offset -> converted to UTC.
   Every entry is one ``os.log`` artifact (capped by max_artifacts) and one text line; curated events (SSH / sudo /
   sessions, syslog.classify) are stored additionally with their curated type.

2. NATIVE *.tracev3 (/private/var/db/diagnostics/{Persist,Special,Signpost,HighVolume}/) - STRUCTURAL reader built
   from the publicly documented layout (libyal dtformats 'Apple Unified Logging and Activity Tracing formats';
   no third-party code): header chunk (0x1000: mach timebase, boot UUID, build, hardware model, time zone), catalog
   chunks (0x600b: image UUIDs, subsystem strings), chunksets (0x600d: LZ4 'bv41' blocks) holding firehose (0x6001),
   oversize (0x6002), statedump (0x6003) and simpledump (0x6004) chunks.
   * simpledump: message + subsystem are stored as text -> ``os.log`` artifacts.
   * statedump: title + decoder + (plist) data -> ``os.log`` artifacts.
   * firehose / oversize: format strings live in uuidtext / dsc files and are NOT resolved; the string arguments
     embedded in each tracepoint are extracted and indexed as text with the entry's time, process id and log type.
   Times: continuous time -> wall clock using the header's wall-clock base and mach timebase (approximate; the
   timesync database is not applied) - labelled in ``ts_basis``.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import struct
import uuid
from typing import Optional

from ..linux.syslog import classify
from ..os_common import iso, lz4_block
from . import art

# ------------------------------------------------------------------ exports
_TS = re.compile(r"^(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)(\.\d+)?([+-]\d\d:?\d\d|Z)?$")
_TEXT = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(\.\d+)?([+-]\d{4})\s+(0x[0-9a-f]+)\s+(\w+)\s+(0x[0-9a-f]+)\s+"
                   r"(\d+)\s+(\d+)\s+(.*)$")
_MSG = re.compile(r"^([^:\[\]]+?)(?:\[(\d+)\])?: (?:\(([^)]*)\) )?(?:\[([^\]]+)\] )?(.*)$", re.S)


def _ts(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    m = _TS.match(s.strip())
    if not m:
        return None
    base = _dt.datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S")
    frac = float(m.group(3) or 0)
    z = (m.group(4) or "Z").replace(":", "")
    off = 0 if z == "Z" else (1 if z[0] == "+" else -1) * (int(z[1:3]) * 60 + int(z[3:5]))
    return (base - _dt.timedelta(minutes=off)).replace(tzinfo=_dt.timezone.utc).timestamp() + frac


def is_export(name: str, head: bytes) -> Optional[str]:
    h = head[:8192].decode("utf-8", "replace")
    if '"eventMessage"' in h and '"timestamp"' in h:
        return "ndjson" if h.lstrip().startswith("{") else "json"
    if h.lstrip().startswith(("Timestamp", "Filtering the log data")) and "Thread" in h[:400] and \
            "Type" in h[:400]:
        return "text"
    return None


def _entry(e: dict) -> dict:
    proc = e.get("processImagePath") or ""
    return {"process": re.split(r"/", proc)[-1] or None, "process_path": proc or None, "pid": e.get("processID"),
            "thread": e.get("threadID"), "sender": e.get("senderImagePath"), "subsystem": e.get("subsystem") or None,
            "category": e.get("category") or None, "message_type": e.get("messageType"),
            "event_type": e.get("eventType"), "user_id": e.get("userID"), "boot_uuid": e.get("bootUUID"),
            "activity_id": e.get("activityIdentifier"), "trace_id": e.get("traceID"),
            "format_string": e.get("formatString"), "timestamp_recorded": e.get("timestamp")}


def parse_export(raw: bytes, name: str, style: str, limit: int, max_text: int) -> dict:
    text = raw.decode("utf-8", "replace")
    items: list[tuple[Optional[float], str, dict]] = []
    if style in ("json", "ndjson"):
        objs = []
        if style == "json":
            try:
                j = json.loads(text)
                objs = j if isinstance(j, list) else []
            except ValueError:
                style = "ndjson"
        if style == "ndjson":
            for line in text.splitlines():
                line = line.strip().rstrip(",")
                if line.startswith("{"):
                    try:
                        objs.append(json.loads(line))
                    except ValueError:
                        continue
        for e in objs:
            if isinstance(e, dict) and ("eventMessage" in e or "timestamp" in e):
                items.append((_ts(e.get("timestamp")), e.get("eventMessage") or "", _entry(e)))
    else:
        for line in text.splitlines():
            m = _TEXT.match(line)
            if not m:
                if items and line and not line.startswith(("Timestamp", "---")):
                    t, msg, d = items[-1]
                    items[-1] = (t, msg + "\n" + line, d)
                continue
            t, frac, z, thread, typ, act, pid, ttl, rest = m.groups()
            mm = _MSG.match(rest)
            proc, lib, sub, msg = (mm.group(1), mm.group(3), mm.group(4), mm.group(5)) if mm else (None, None, None,
                                                                                                    rest)
            items.append((_ts(f"{t}{frac or ''}{z}"), msg, {"process": proc, "pid": int(pid), "thread": thread,
                                                            "message_type": typ, "activity_id": act,
                                                            "library": lib, "subsystem": sub,
                                                            "timestamp_recorded": f"{t}{frac or ''}{z}"}))
    arts, lines, ntext, curated = [], [], 0, 0
    first = last = None
    for i, (ts, msg, d) in enumerate(items):
        if ts is not None:
            first = ts if first is None else min(first, ts)
            last = ts if last is None else max(last, ts)
        proc = d.get("process") or "?"
        if ntext < max_text:
            lines.append(f"{iso(ts) or '-'} {proc}[{d.get('pid') or ''}] {d.get('subsystem') or ''}: {msg}"[:2000])
            ntext += len(lines[-1]) + 1
        if len(arts) >= limit:
            continue
        d = {**d, "message": msg[:8000], "index": i, "export_style": style,
             "ts_basis": "timestamp of the log show export (offset in the record, converted to UTC)"}
        arts.append(art("os.log", ts, f"{proc}: {' '.join(msg.split())[:200]}", d, f"ulog:{name}:{i}", "unified_log"))
        c = classify(proc, msg)
        if c and len(arts) < limit:
            typ, ev, cd, title = c
            arts.append(art(typ, ts, title, {**cd, "process": proc, "pid": d.get("pid"), "message": msg[:2000],
                                             "export_index": i}, f"ulog:{name}:{i}:{ev}", "unified_log"))
            curated += 1
    meta = {"os_artifact": "unified_log_export", "export_style": style, "entries": len(items),
            "curated_events": curated, "first": iso(first), "last": iso(last),
            "support_note": "macOS unified log export (log show) parsed: one os.log artifact per entry; times UTC."}
    if len(items) > len(arts):
        meta["artifacts_dropped"] = max(0, len(items) - len(arts))
    return {"artifacts": arts, "text": f"macOS unified log export ({style}): {len(items)} entries\n" + "\n".join(lines),
            "meta": meta, "doc_time": first}


# ------------------------------------------------------------------ native tracev3
T_HEADER, T_CATALOG, T_CHUNKSET = 0x1000, 0x600B, 0x600D
T_FIREHOSE, T_OVERSIZE, T_STATEDUMP, T_SIMPLEDUMP = 0x6001, 0x6002, 0x6003, 0x6004
LOG_TYPES = {0x00: "Default", 0x01: "Info", 0x02: "Debug", 0x10: "Error", 0x11: "Fault"}
ACT_TYPES = {0x2: "activity", 0x3: "trace", 0x4: "log", 0x6: "signpost", 0x7: "loss"}
_PRINT = re.compile(rb"[\x20-\x7e]{3,}")


def is_tracev3(head: bytes) -> bool:
    return len(head) >= 16 and struct.unpack_from("<I", head, 0)[0] == T_HEADER and \
        struct.unpack_from("<Q", head, 8)[0] < 0x10000


def _chunks(b: bytes, start: int = 0):
    off = start
    while off + 16 <= len(b):
        tag, sub, size = struct.unpack_from("<IIQ", b, off)
        if size > len(b) - off - 16:
            yield tag, sub, b[off + 16:]
            return
        yield tag, sub, b[off + 16:off + 16 + size]
        off += 16 + size
        off += (-off) % 8


def _cstr(b: bytes) -> str:
    return b.split(b"\0", 1)[0].decode("utf-8", "replace")


def header_info(d: bytes) -> dict:
    out: dict = {}
    if len(d) < 40:
        return out
    numer, denom, ct, wall = struct.unpack_from("<IIQQ", d, 0)
    bias, dst = struct.unpack_from("<iI", d, 28)
    out.update(timebase_numerator=numer, timebase_denominator=denom, continuous_time=ct, bias_minutes=bias,
               daylight_saving=dst)
    if 315532800 <= wall <= 4102444800:
        out["wall_time"] = wall
    p = 40
    while p + 8 <= len(d):
        tag, size = struct.unpack_from("<II", d, p)
        body = d[p + 8:p + 8 + size]
        if tag == 0x6100 and len(body) >= 8:
            out["subchunk_continuous_time"] = struct.unpack_from("<Q", body, 0)[0]
        elif tag == 0x6101 and len(body) >= 56:
            out["build_version"] = _cstr(body[8:24])
            out["hardware_model"] = _cstr(body[24:56])
        elif tag == 0x6102 and len(body) >= 24:
            out["boot_uuid"] = str(uuid.UUID(bytes=bytes(body[:16]))).upper()
            out["logd_pid"] = struct.unpack_from("<I", body, 16)[0]
        elif tag == 0x6103:
            out["timezone_path"] = _cstr(body)
        elif tag not in (0x6100, 0x6101, 0x6102, 0x6103):
            break
        p += 8 + size
    return out


def catalog_info(d: bytes) -> dict:
    if len(d) < 24:
        return {}
    sub_off, proc_off, nproc, _sc_off, nsub = struct.unpack_from("<HHHHH", d, 0)
    earliest = struct.unpack_from("<Q", d, 16)[0]
    base = 24
    uuids = [str(uuid.UUID(bytes=bytes(d[base + i:base + i + 16]))).upper() for i in range(0, sub_off - 15, 16)
             if base + i + 16 <= len(d)]
    subs = [s for s in d[base + sub_off:base + proc_off].split(b"\0") if s]
    return {"uuids": uuids, "subsystem_strings": [s.decode("utf-8", "replace") for s in subs],
            "process_entries": nproc, "sub_chunks": nsub, "earliest_firehose_time": earliest}


def decompress_chunkset(d: bytes) -> bytes:
    out = bytearray()
    p = 0
    while p + 4 <= len(d):
        sig = d[p:p + 4]
        if sig == b"bv41":
            usize, csize = struct.unpack_from("<II", d, p + 4)
            out += lz4_block(d[p + 12:p + 12 + csize], max_out=usize)[:usize]
            p += 12 + csize
        elif sig == b"bv4-":
            usize = struct.unpack_from("<I", d, p + 4)[0]
            out += d[p + 8:p + 8 + usize]
            p += 8 + usize
        else:   # 'bv4$' end marker or anything else
            break
    return bytes(out)


class _Clock:
    def __init__(self, h: dict):
        self.ok = bool(h.get("wall_time"))
        self.wall = h.get("wall_time") or 0
        self.ct0 = h.get("continuous_time") or h.get("subchunk_continuous_time") or 0
        n, d = h.get("timebase_numerator") or 1, h.get("timebase_denominator") or 1
        self.ratio = n / d if d else 1.0

    def __call__(self, ct: int) -> Optional[float]:
        if not self.ok:
            return None
        return self.wall + (ct - self.ct0) * self.ratio / 1e9


def _strings(b: bytes) -> list[str]:
    return [m.group(0).decode("ascii", "replace") for m in _PRINT.finditer(b)]


def parse_tracev3(raw: bytes, name: str, limit: int, max_text: int) -> Optional[dict]:
    h: dict = {}
    clock = None
    cat: dict = {"uuids": [], "subsystem_strings": []}
    counts = {"firehose": 0, "simpledump": 0, "statedump": 0, "oversize": 0, "chunksets": 0, "chunkset_errors": 0}
    arts, lines, ntext = [], [], 0
    first = last = None
    for tag, _sub, d in _chunks(raw):
        if tag == T_HEADER:
            h = header_info(d)
            clock = _Clock(h)
        elif tag == T_CATALOG:
            c = catalog_info(d)
            cat["uuids"] += c.get("uuids", [])
            cat["subsystem_strings"] += c.get("subsystem_strings", [])
        elif tag == T_CHUNKSET:
            counts["chunksets"] += 1
            try:
                inner = decompress_chunkset(d)
            except ValueError:
                counts["chunkset_errors"] += 1
                continue
            for itag, _isub, cd in _chunks(inner):
                ents = _inner(itag, cd, clock or _Clock({}), counts)
                for ts, kind, title, data, line in ents:
                    if ts is not None:
                        first = ts if first is None else min(first, ts)
                        last = ts if last is None else max(last, ts)
                    if ntext < max_text:
                        lines.append(line[:2000])
                        ntext += len(lines[-1]) + 1
                    if kind and len(arts) < limit:
                        data["ts_basis"] = ("header wall clock + continuous-time delta × mach timebase "
                                            "(approximate; timesync not applied)")
                        data["boot_uuid"] = h.get("boot_uuid")
                        arts.append(art("os.log", ts, title, data, f"tracev3:{name}:{len(arts)}", "unified_log"))
    if not h:
        return None
    meta = {"os_artifact": "tracev3", "tracev3_header": h, "tracev3_counts": counts,
            "tracev3_catalog_uuids": len(cat["uuids"]), "tracev3_subsystems": sorted(set(cat["subsystem_strings"]))[:200],
            "first": iso(first), "last": iso(last), "support_level": "partial",
            "support_note": "Native unified log (tracev3): structure read; simpledump / statedump messages stored; "
                            "firehose messages are NOT rendered (format strings live in uuidtext / dsc) - their "
                            "string arguments are indexed. For full messages export with 'log show --style ndjson' "
                            "and add the export as evidence."}
    head = (f"macOS unified log {name}: build {h.get('build_version') or '?'}, model {h.get('hardware_model') or '?'}, "
            f"boot {h.get('boot_uuid') or '?'}, time zone {h.get('timezone_path') or '?'}")
    subs = "Subsystems: " + ", ".join(sorted(set(cat["subsystem_strings"]))[:500])
    return {"artifacts": arts, "text": head + "\n" + subs + "\n" + "\n".join(lines), "meta": meta, "doc_time": first}


def _inner(tag: int, d: bytes, clock: _Clock, counts: dict) -> list:
    out = []
    if tag == T_FIREHOSE and len(d) >= 32:
        pid1, pid2 = struct.unpack_from("<QI", d, 0)
        pub_size = struct.unpack_from("<H", d, 16)[0]
        base_ct = struct.unpack_from("<Q", d, 24)[0]
        pub = d[32:32 + max(0, pub_size - 16)]
        p = 0
        while p + 24 <= len(pub):
            act, ltype, flags, fmt_loc, tid, dlo, dhi, dsize = struct.unpack_from("<BBHIQIHH", pub, p)
            if act == 0 and dsize == 0:
                break
            data = pub[p + 24:p + 24 + dsize]
            ts = clock(base_ct + (dlo | (dhi << 32)))
            args = _strings(data)
            counts["firehose"] += 1
            out.append((ts, None, None, None,
                        f"{iso(ts) or '-'} pid {pid1}:{pid2} {ACT_TYPES.get(act, act)}/{LOG_TYPES.get(ltype, ltype)} "
                        f"fmt@0x{fmt_loc:x}: " + " | ".join(args)))
            p += 24 + dsize
            p += (-p) % 8
    elif tag == T_SIMPLEDUMP and len(d) >= 92:
        pid1, pid2, ct, tid = struct.unpack_from("<QQQQ", d, 0)
        sender = str(uuid.UUID(bytes=bytes(d[40:56]))).upper()
        _n, ssz, msz = struct.unpack_from("<III", d, 72)
        sub = _cstr(d[84:84 + ssz])
        msg = _cstr(d[84 + ssz:84 + ssz + msz])
        ts = clock(ct)
        counts["simpledump"] += 1
        out.append((ts, "simpledump", f"{sub or 'log'}: {' '.join(msg.split())[:200]}",
                    {"kind": "simpledump", "message": msg[:8000], "subsystem": sub or None, "pid": pid1,
                     "pid2": pid2, "thread": tid, "sender_uuid": sender},
                    f"{iso(ts) or '-'} pid {pid1} {sub}: {msg}"))
    elif tag == T_STATEDUMP and len(d) >= 248:
        pid1, pid2 = struct.unpack_from("<QI", d, 0)
        ct, act_id = struct.unpack_from("<QQ", d, 16)
        dtype, dsize = struct.unpack_from("<II", d, 48)
        lib, dec, title = _cstr(d[56:120]), _cstr(d[120:184]), _cstr(d[184:248])
        body = d[248:248 + dsize]
        val = None
        if dtype == 1:
            try:
                import plistlib
                val = json.dumps(plistlib.loads(body), default=str)[:8000]
            except Exception:  # noqa: BLE001
                val = None
        ts = clock(ct)
        counts["statedump"] += 1
        out.append((ts, "statedump", f"State dump: {title or dec or '?'}",
                    {"kind": "statedump", "title": title, "decoder_library": lib, "decoder_type": dec,
                     "data_type": dtype, "data": val or " | ".join(_strings(body))[:8000], "pid": pid1,
                     "activity_id": act_id}, f"{iso(ts) or '-'} statedump {title}: {val or ''}"))
    elif tag == T_OVERSIZE and len(d) >= 32:
        pid1 = struct.unpack_from("<Q", d, 0)[0]
        ct, ref = struct.unpack_from("<QI", d, 16)
        ts = clock(ct)
        counts["oversize"] += 1
        out.append((ts, None, None, None, f"{iso(ts) or '-'} pid {pid1} oversize #{ref}: "
                    + " | ".join(_strings(d[32:]))))
    return out
