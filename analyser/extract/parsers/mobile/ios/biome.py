"""Apple Biome streams: SEGB files (iOS 15+, /private/var/mobile/Library/Biome/streams/{public,restricted}/<Stream>/
local/<n> and .../remote/<device>/<n>; also /private/var/db/biome).

Container formats (from the published CCL Forensics ccl_segb reader, MIT - format knowledge only, re-implemented):
  SEGB v1  56-byte header: u32 end-of-data offset at 0, magic "SEGB" at 52. Records from offset 56: 32-byte header
           ``<iiddIi`` = length, state (1 written, 3 deleted, 4 unknown), timestamp1, timestamp2 (Cocoa s),
           CRC-32 of the data, unknown; then the data, padded to 8 bytes (file offset).
  SEGB v2  32-byte header ``<4sid16s`` = "SEGB", entry count, creation (Cocoa s), padding. Trailer of
           ``count`` x 16 bytes at the end of the file ``<iid`` = end offset (relative to byte 32), state,
           timestamp (Cocoa s). Each entry: u32 CRC-32, i32 unknown, data; padded to 4 bytes.
Record payloads are protocol buffers without a schema. Every payload is decoded generically (field number ->
value, nested messages where they parse cleanly) and kept with its raw bytes (hex). Known streams map fields
(field numbers from iLEAPP biomeInfocus.py / biomeNotificationUsage.py / biomeAppWebUsage.py / biomeBacklight.py,
MIT):
  App.InFocus (legacy AppLaunch)  1 launch reason, 3 starting (1 = came to foreground, 0 = left), 4 time (Cocoa),
                                  6 bundle id, 9 short version, 10 exact version, 13 display type  -> app.usage
  Notification.Usage              1 unique id, 2 time, 3 usage type, 4 bundle id, 5 notification id, 8 title,
                                  9 subtitle, 12 thread id, 15 contact ids, 16 is group, 18 body length
                                                                                       -> app.notification
  App.WebUsage                    1 guid, 2 time, 3 usage state, 4 url, 5 domain, 6 bundle id, 8 trusted -> app.usage
  Backlight / Device.Display.Backlight  1 time, 2 backlight level                     -> device.state
Every other stream -> phone.event (``event_kind: biome``) with the decoded fields.
The stream name is taken from the logical path (``.../streams/<scope>/<Stream>/local/...``) when the ingest supplies
it; without a path, only App.InFocus is recognised (by its field shape). Records marked deleted in the SEGB
container are kept with ``segb_state: deleted`` (record data still present in the file).
"""
from __future__ import annotations

import math
import re
import struct
import zlib

from .. import file_decoder
from ._common import cocoa, mk, result, utc_keys

MAX_FILE = 128 * 1024 * 1024
STATES = {1: "written", 3: "deleted", 4: "unknown"}
NOTIF_USAGE = {0: "Unknown", 1: "Receive", 2: "DefaultAction", 3: "SuppAction", 4: "Clear", 5: "ClearAll",
               6: "IndirectClear", 7: "Hidden", 8: "Orb", 9: "Dismiss", 10: "AppLaunch", 11: "Expired",
               12: "TapCoalesce", 13: "Deduped", 14: "DevActivated", 15: "DevUnlocked", 16: "Pulldown",
               17: "ReceivedAndDeliveredActively", 18: "ReceivedAndDeliveredPassively", 19: "Modified",
               20: "TapExpand", 21: "ShortLookDefaultAction", 22: "ShortLookDismiss", 23: "ShortLookClear",
               24: "LongLookDefaultAction", 25: "LongLookCustomAction", 26: "LongLookDismiss", 27: "LongLookRepark"}
_STREAM_RE = re.compile(r"(?i)/streams/(?:public|restricted)/([^/]+)/(?:local|remote)\b")


def is_segb(head: bytes) -> int:
    """2 for SEGB v2, 1 for SEGB v1, 0 otherwise."""
    if len(head) >= 32 and head[:4] == b"SEGB":
        return 2
    if len(head) >= 56 and head[52:56] == b"SEGB":
        return 1
    return 0


def segb_records(buf: bytes):
    """Yield (offset, state, ts_raw, ts2_raw, crc_ok, data) from a SEGB v1 or v2 buffer."""
    v = is_segb(buf[:64])
    if v == 1:
        end = min(struct.unpack_from("<I", buf, 0)[0] or len(buf), len(buf))
        pos = 56
        while pos + 32 <= end:
            ln, st, t1, t2, crc, _unk = struct.unpack_from("<iiddIi", buf, pos)
            if ln < 0 or pos + 32 + ln > len(buf):
                break
            if ln == 0:                      # empty slot: skip its header
                pos += 32
                continue
            data = buf[pos + 32:pos + 32 + ln]
            yield pos + 32, st, t1, t2, zlib.crc32(data) == crc, data
            pos += 32 + ln
            if pos % 8:
                pos += 8 - pos % 8
    elif v == 2:
        _m, count, _created, _pad = struct.unpack_from("<4sid16s", buf, 0)
        if count <= 0 or 32 + count * 16 > len(buf):
            return
        tstart = len(buf) - count * 16
        trailer = []
        for i in range(count):
            eo, st, t = struct.unpack_from("<iid", buf, tstart + i * 16)
            if st not in STATES or eo <= 0:
                continue
            trailer.append((eo, st, t))
        trailer.sort(key=lambda x: x[0])
        pos = 32
        prev = None
        for eo, st, t in trailer:
            if st == 4:
                continue
            if prev and eo == prev[0]:
                yield prev[1], st, t, None, prev[2], prev[3]
                continue
            ln = eo + 32 - pos
            if ln < 8 or pos + ln > tstart:
                continue
            raw = buf[pos:pos + ln]
            crc, _unk = struct.unpack_from("<Ii", raw, 0)
            data = raw[8:]
            ok = zlib.crc32(data) == crc
            yield pos + 8, st, t, None, ok, data
            prev = (eo, pos + 8, ok, data)
            pos += ln
            if eo % 4:
                pos += 4 - eo % 4


# ------------------------------------------------------------------ generic protobuf
def _varint(b: bytes, p: int):
    r = s = 0
    while True:
        if p >= len(b) or s > 63:
            raise ValueError("varint")
        x = b[p]
        p += 1
        r |= (x & 0x7F) << s
        if not x & 0x80:
            return r, p
        s += 7


def proto_fields(b: bytes) -> list:
    out, p = [], 0
    while p < len(b):
        key, p = _varint(b, p)
        fn, wt = key >> 3, key & 7
        if fn == 0:
            raise ValueError("field 0")
        if wt == 0:
            v, p = _varint(b, p)
        elif wt == 1:
            if p + 8 > len(b):
                raise ValueError("trunc")
            v, p = ("f64", b[p:p + 8]), p + 8
        elif wt == 2:
            ln, p = _varint(b, p)
            if p + ln > len(b):
                raise ValueError("trunc")
            v, p = b[p:p + ln], p + ln
        elif wt == 5:
            if p + 4 > len(b):
                raise ValueError("trunc")
            v, p = ("f32", b[p:p + 4]), p + 4
        else:
            raise ValueError("wire type")
        out.append((fn, wt, v))
    return out


def _printable(s: str) -> bool:
    return bool(s) and all(c.isprintable() or c in "\r\n\t" for c in s)


def decode_value(wt: int, v, depth: int = 0):
    """Wire value -> int / float / str / nested dict / {hex, len}. Length-delimited values that are clean UTF-8
    text are read as text, else as a nested message when they parse completely, else kept as hex."""
    if wt == 0:
        return v
    if wt in (1, 5):
        kind, raw = v
        f = struct.unpack("<d" if kind == "f64" else "<f", raw)[0]
        if math.isfinite(f) and (f == 0 or 1e-9 < abs(f) < 1e15):
            return f
        return int.from_bytes(raw, "little")
    b = bytes(v)
    try:
        s = b.decode("utf-8")
        if _printable(s):
            return s
    except UnicodeDecodeError:
        pass
    if depth < 6 and b:
        try:
            return decode_message(b, depth + 1)
        except ValueError:
            pass
    return {"hex": b[:512].hex(), "len": len(b)}


def decode_message(b: bytes, depth: int = 0) -> dict:
    """Protobuf message -> {"<field number>": value or [values] when repeated}. Raises ValueError if b is not a
    complete, well-formed message."""
    out: dict = {}
    for fn, wt, v in proto_fields(b):
        out.setdefault(str(fn), []).append(decode_value(wt, v, depth))
    return {k: (x[0] if len(x) == 1 else x) for k, x in out.items()}


# ------------------------------------------------------------------ stream mapping
def stream_of(ctx) -> str | None:
    p = (ctx.path or "").replace("\\", "/")
    m = _STREAM_RE.search(p)
    return m.group(1) if m else None


def _s(d, k):
    v = d.get(k)
    return v if isinstance(v, str) else None


def _n(d, k):
    v = d.get(k)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _looks_infocus(d: dict) -> bool:
    b = _s(d, "6")
    return bool(b and "." in b and " " not in b) and isinstance(d.get("4"), float) and isinstance(d.get("3"), int)


def _match(head: bytes, ctx) -> bool:
    return is_segb(head) > 0


@file_decoder("ios.biome", "ios", _match)
def parse(opener, size: int, limit: int, ctx):
    with opener() as f:
        buf = f.read(min(size or MAX_FILE, MAX_FILE))
    ver = is_segb(buf[:64])
    if not ver:
        return None
    stream = stream_of(ctx)
    remote = True if "/remote/" in (ctx.path or "").replace("\\", "/") else None
    sl = (stream or "").lower()
    arts = []
    bad = 0
    for off, st, t1, t2, crc_ok, data in segb_records(buf):
        if len(arts) >= limit:
            break
        try:
            d = decode_message(data) if data else {}
        except ValueError:
            d, bad = {}, bad + 1
        segb_ts = cocoa(t1)
        base = {"stream": stream, "segb_version": ver, "synced_from_other_device": remote, "segb_offset": off, "segb_state": STATES.get(st, st),
                "segb_ts": segb_ts, "segb_ts2": cocoa(t2) if t2 is not None else None, "crc_ok": crc_ok,
                "deleted": True if st == 3 else None, "fields": d or None,
                "raw_hex": data[:4096].hex(), "raw_len": len(data), "raw_truncated": True if len(data) > 4096 else None}
        tail = f"segb;offset={off}"
        if sl in ("app.infocus", "applaunch", "app.launch") or (not stream and _looks_infocus(d)):
            raw_t = _n(d, "4")
            ts = cocoa(raw_t) or segb_ts
            starting = d.get("3")
            bundle = _s(d, "6")
            base.update({"stream": stream or "App.InFocus (inferred from field shape)", "usage_kind": "in_focus",
                         "bundle_id": bundle, "starting": None if starting is None else bool(starting),
                         "launch_reason": _s(d, "1"), "short_version": _s(d, "9"), "exact_version": _s(d, "10"),
                         "display_type_raw": d.get("13"), **utc_keys(raw_t if cocoa(raw_t) else t1, ts)})
            verb = "came to foreground" if starting else "left foreground" if starting is not None else "in focus"
            arts.append(mk("app.usage", ts, f"App {verb}: {bundle or '(unknown app)'}", base, "Biome", tail,
                           slug="biome"))
        elif sl == "notification.usage":
            raw_t = _n(d, "2")
            ts = cocoa(raw_t) or segb_ts
            ut = d.get("3")
            base.update({"bundle_id": _s(d, "4"), "event": NOTIF_USAGE.get(ut, ut) if isinstance(ut, int) else None,
                         "usage_type_raw": ut, "notification_title": _s(d, "8"), "notification_subtitle": _s(d, "9"),
                         "thread_id": _s(d, "12"), "contact_ids": d.get("15"), "is_group": d.get("16"),
                         "body_length": d.get("18"), "notification_id": _s(d, "5"), "unique_id": _s(d, "1"),
                         **utc_keys(raw_t if cocoa(raw_t) else t1, ts)})
            ttl = f"Notification {base.get('event') or ''}: {_s(d, '4') or '(unknown app)'}"
            if _s(d, "8"):
                ttl += f" · {_s(d, '8')}"
            arts.append(mk("app.notification", ts, ttl, base, "Biome", tail, slug="biome"))
        elif sl == "app.webusage":
            raw_t = _n(d, "2")
            ts = cocoa(raw_t) or segb_ts
            base.update({"usage_kind": "web_usage", "url": _s(d, "4"), "domain": _s(d, "5"), "bundle_id": _s(d, "6"),
                         "usage_state_raw": d.get("3"), "usage_trusted": d.get("8"), "guid": _s(d, "1"),
                         **utc_keys(raw_t if cocoa(raw_t) else t1, ts)})
            arts.append(mk("app.usage", ts, f"Web usage: {_s(d, '5') or _s(d, '4') or ''} in {_s(d, '6') or '?'}",
                           base, "Biome", tail, slug="biome"))
        elif sl in ("backlight", "device.display.backlight"):
            raw_t = _n(d, "1")
            ts = cocoa(raw_t) or segb_ts
            lvl = d.get("2")
            base.update({"state": "backlight", "value": lvl, **utc_keys(raw_t if cocoa(raw_t) else t1, ts)})
            arts.append(mk("device.state", ts, f"Device: backlight level {lvl}", base, "Biome", tail, slug="biome"))
        else:
            strs = [v for v in d.values() if isinstance(v, str)][:3]
            base.update(utc_keys(t1, segb_ts))
            arts.append(mk("phone.event", segb_ts, f"Biome {stream or 'record'}" + (f": {' · '.join(strs)}"[:200]
                                                                                    if strs else ""),
                           {"event_kind": "biome", **base}, "Biome", tail, slug="biome"))
    return result(arts, [], "Biome SEGB stream (iOS)", stream=stream, segb_version=ver, undecodable_payloads=bad
                  or None) or ([], [], {"app": "Biome SEGB stream (iOS)", "records": 0, "stream": stream,
                                        "segb_version": ver})
