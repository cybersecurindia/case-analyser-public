"""Prefetch (.pf), Recycle Bin ($I / INFO2), SRUM (SRUDB.dat), $UsnJrnl:$J and $LogFile (summary).

Prefetch uses libscca-python (LGPL-3, as a library: all versions 17/23/26/30/31, Win10/11 MAM/LZXPRESS-Huffman
compressed files). SRUM uses libesedb-python (already a dependency). Recycle Bin and USN journal parsers are our own.
"""
from __future__ import annotations

import collections
import datetime as _dt
import os
import re
import struct
import tempfile
from typing import Optional

from ._common import Capped, art, filetime, guid, iso, sid, utf16z

# ======================================================================= Prefetch


def prefetch(opener, name: str, limit: int) -> dict:
    import pyscca
    f = pyscca.file()
    fo = opener()
    try:
        f.open_file_object(fo)
        exe = f.executable_filename or ""
        runs = f.run_count
        times = []
        for i in range(8):
            try:
                t = filetime(f.get_last_run_time_as_integer(i))
            except Exception:  # noqa: BLE001
                t = None
            if t:
                times.append(t)
        files = []
        for i in range(f.number_of_filenames or 0):
            try:
                files.append(f.get_filename(i))
            except Exception:  # noqa: BLE001
                pass
        vols = []
        for i in range(f.number_of_volumes or 0):
            try:
                v = f.get_volume_information(i)
                ser = v.serial_number
                vols.append({"device_path": v.device_path,
                             "serial": "%04X-%04X" % (ser >> 16, ser & 0xFFFF) if isinstance(ser, int) else None,
                             "created": iso(filetime(v.get_creation_time_as_integer()))})
            except Exception:  # noqa: BLE001
                pass
        ver = f.format_version
        phash = "%08X" % f.prefetch_hash if isinstance(f.prefetch_hash, int) else None
    finally:
        try:
            f.close()
        finally:
            fo.close()
    exe_path = next((p for p in files if p.upper().endswith("\\" + exe.upper())), None)
    vers = {17: "Windows XP/2003", 23: "Windows Vista/7", 26: "Windows 8.1", 30: "Windows 10/11", 31: "Windows 11"}
    base = {"executable": exe, "executable_path": exe_path, "run_count": runs, "prefetch_hash": phash,
            "format_version": ver, "windows_version": vers.get(ver), "volumes": vols,
            "files_referenced": len(files), "files": files[:300], "prefetch_file": name,
            "run_times": [iso(t) for t in times]}
    arts = Capped(limit)
    # one artifact per recorded run time (the most recent carries the full detail)
    for i, t in enumerate(sorted(times, reverse=True)):
        d = dict(base) if i == 0 else {"executable": exe, "executable_path": exe_path, "run_count": runs,
                                       "prefetch_file": name, "run_index": i + 1, "prefetch_hash": phash}
        d["run_time"] = iso(t)
        d["ts_basis"] = "last run time" if i == 0 else f"previous run time #{i + 1}"
        arts.add(art("win.prefetch", t, f"Program executed (Prefetch): {exe}" + (f", {runs} run{'s' if runs != 1 else ''}"
                                                                                 if i == 0 and runs else ""),
                     d, f"prefetch:{name}:run{i + 1}", "prefetch"))
    if not times:
        arts.add(art("win.prefetch", None, f"Prefetch: {exe}", base, f"prefetch:{name}", "prefetch"))
    text = "\n".join([f"Prefetch {name}: {exe} run {runs} times", "Run times: " + ", ".join(iso(t) or "" for t in times),
                      "Volumes: " + "; ".join(f"{v['device_path']} {v.get('serial') or ''}" for v in vols),
                      "Files referenced:"] + files)
    return {"artifacts": arts.items, "text": text,
            "meta": {"windows_artifact": "prefetch", "prefetch": {k: v for k, v in base.items() if k != "files"}},
            "doc_time": max(times) if times else None}


# ======================================================================= Recycle Bin
def recycle_i(data: bytes, name: str) -> Optional[dict]:
    if len(data) < 24:
        return None
    ver, size = struct.unpack_from("<QQ", data, 0)
    ts = filetime(data[16:24])
    if ver == 1 and len(data) >= 24 + 520:
        path = utf16z(data, 24, 520)
    elif ver == 2 and len(data) >= 28:
        n = struct.unpack_from("<I", data, 24)[0]
        path = data[28:28 + 2 * n].decode("utf-16-le", "replace").rstrip("\0")
    else:
        return None
    if not path:
        return None
    rname = "$R" + name[2:] if name.upper().startswith("$I") else None
    d = {"original_path": path, "original_name": re.split(r"[\\/]", path)[-1], "size": size,
         "deleted": iso(ts), "format_version": ver, "index_file": name, "content_file": rname}
    a = art("win.recycle", ts, f"Deleted to Recycle Bin: {path}", d, f"recycle:{name}", "recycle_bin")
    return {"artifacts": [a], "text": f"Recycle Bin index {name}\nOriginal path: {path}\nDeleted: {iso(ts)}\nSize: {size}",
            "meta": {"windows_artifact": "recycle_bin", "recycle": d}, "doc_time": ts}


def recycle_info2(data: bytes, name: str, limit: int) -> Optional[dict]:
    if len(data) < 20:
        return None
    rec = struct.unpack_from("<I", data, 12)[0]
    if rec != 800:
        return None
    arts = Capped(limit)
    lines = [f"Recycle Bin INFO2 ({name})"]
    off = 20
    while off + 800 <= len(data):
        r = data[off:off + 800]
        ansi = r[:260].split(b"\0")[0].decode("cp1252", "replace")
        idx, drive = struct.unpack_from("<II", r, 260)
        ts = filetime(r[268:276])
        size = struct.unpack_from("<I", r, 276)[0]
        uni = utf16z(r, 280, 520) or ansi
        d = {"original_path": uni, "original_name": re.split(r"[\\/]", uni)[-1], "size": size, "deleted": iso(ts),
             "index": idx, "drive": chr(65 + drive) if drive < 26 else drive, "index_file": name,
             "content_file": f"D{chr(65 + drive) if drive < 26 else '?'}{idx}", "format_version": "INFO2",
             "purged": ansi[:1] == "\0" or not ansi or None}
        arts.add(art("win.recycle", ts, f"Deleted to Recycle Bin: {uni}", d, f"recycle:{name}:{idx}", "recycle_bin"))
        lines.append(f"{iso(ts)}  {uni}  ({size} bytes)")
        off += 800
    return {"artifacts": arts.items, "text": "\n".join(lines), "meta": {"windows_artifact": "recycle_bin",
                                                                          "recycle_entries": len(arts.items)}}


# ======================================================================= SRUM
APP_USAGE = "{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}"
NET_USAGE = "{973F5D5C-1D90-4944-BE8E-24B94231A174}"
NET_CONN = "{DD6636C4-8929-4683-974E-22C046A43763}"
OLE_EPOCH = _dt.datetime(1899, 12, 30, tzinfo=_dt.timezone.utc)


def _ese_val(rec, i):
    try:
        t = rec.get_column_type(i)
        if t in (1,):   # boolean
            return rec.get_value_data_as_integer(i)
        if t in (2, 3, 4, 14, 15, 17):   # integers
            return rec.get_value_data_as_integer(i)
        if t == 5:  # currency / int64
            return rec.get_value_data_as_integer(i)
        if t in (6, 7):
            return rec.get_value_data_as_floating_point(i)
        if t == 8:  # date time (OLE automation date as double)
            b = rec.get_value_data(i)
            if b and len(b) == 8:
                v = struct.unpack("<d", b)[0]
                try:
                    return (OLE_EPOCH + _dt.timedelta(days=v)).timestamp()
                except OverflowError:
                    return None
            return None
        if t in (10, 12):
            return rec.get_value_data_as_string(i)
        return rec.get_value_data(i)
    except Exception:  # noqa: BLE001
        return None


def _rows(table, max_rows: int):
    cols = [table.get_column(i).name for i in range(table.number_of_columns)]
    for r in range(min(table.number_of_records, max_rows)):
        try:
            rec = table.get_record(r)
        except Exception:  # noqa: BLE001
            continue
        yield {c: _ese_val(rec, i) for i, c in enumerate(cols)}


def srum(opener, name: str, limit: int) -> Optional[dict]:
    import pyesedb
    fd, tmp = tempfile.mkstemp(prefix="ca_srum_", suffix=".dat")
    try:
        with os.fdopen(fd, "wb") as out, opener() as src:
            while True:
                b = src.read(4 << 20)
                if not b:
                    break
                out.write(b)
        db = pyesedb.file()
        db.open(tmp)
        try:
            tables = {db.get_table(i).name: db.get_table(i) for i in range(db.number_of_tables)}
            if "SruDbIdMapTable" not in tables:
                db.close()
                return None
            ids = {}
            for r in _rows(tables["SruDbIdMapTable"], 2_000_000):
                blob = r.get("IdBlob")
                typ = r.get("IdType")
                val = None
                if isinstance(blob, bytes):
                    if typ == 3:
                        val = sid(blob)
                    else:
                        try:
                            val = blob.decode("utf-16-le").rstrip("\0")
                        except UnicodeDecodeError:
                            val = blob.hex()
                ids[r.get("IdIndex")] = val
            arts = Capped(limit)
            lines = [f"SRUM database {name}"]
            counts = collections.Counter()
            if APP_USAGE in tables:
                for r in _rows(tables[APP_USAGE], limit):
                    app = ids.get(r.get("AppId")) or f"app id {r.get('AppId')} (not in SruDbIdMapTable)"
                    user = ids.get(r.get("UserId"))
                    ts = r.get("TimeStamp")
                    short = re.split(r"[\\/]", app or "")[-1] or app
                    d = {"app": app, "name": short, "user_sid": user,
                         "foreground_cycle_time": r.get("ForegroundCycleTime"),
                         "background_cycle_time": r.get("BackgroundCycleTime"), "face_time": r.get("FaceTime"),
                         "foreground_bytes_read": r.get("ForegroundBytesRead"),
                         "foreground_bytes_written": r.get("ForegroundBytesWritten"),
                         "background_bytes_read": r.get("BackgroundBytesRead"),
                         "background_bytes_written": r.get("BackgroundBytesWritten"),
                         "record_id": r.get("AutoIncId"), "ts_basis": "SRUM interval end (hourly roll-up)"}
                    arts.add(art("win.srum.app", ts, f"App resource usage (SRUM): {short}", d,
                                 f"srum:{APP_USAGE}:{r.get('AutoIncId')}", "srum"))
                    counts["app_usage"] += 1
                    lines.append(f"{iso(ts)} app {app} user {user}")
            if NET_USAGE in tables:
                for r in _rows(tables[NET_USAGE], limit):
                    app = ids.get(r.get("AppId")) or f"app id {r.get('AppId')} (not in SruDbIdMapTable)"
                    ts = r.get("TimeStamp")
                    short = re.split(r"[\\/]", app or "")[-1] or app
                    sent, recv = r.get("BytesSent") or 0, r.get("BytesRecvd") or 0
                    d = {"app": app, "name": short, "user_sid": ids.get(r.get("UserId")), "bytes_sent": sent,
                         "bytes_received": recv, "interface_luid": r.get("InterfaceLuid"),
                         "l2_profile_id": r.get("L2ProfileId"), "record_id": r.get("AutoIncId"),
                         "ts_basis": "SRUM interval end (hourly roll-up)"}
                    arts.add(art("win.srum.network", ts, f"Network usage (SRUM): {short} sent {sent:,} B, "
                                                         f"received {recv:,} B", d,
                                 f"srum:{NET_USAGE}:{r.get('AutoIncId')}", "srum"))
                    counts["network_usage"] += 1
                    lines.append(f"{iso(ts)} net {app} sent {sent} recv {recv}")
        finally:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return {"artifacts": arts.items, "text": "\n".join(lines[:200000]),
            "meta": {"windows_artifact": "srum", "srum_tables": sorted(tables)[:80], "srum_counts": dict(counts),
                     "srum_ids": len(ids), "artifacts_dropped": arts.dropped or None}}


# ======================================================================= $UsnJrnl:$J
REASONS = [(0x1, "data overwrite"), (0x2, "data extend"), (0x4, "data truncation"), (0x10, "named data overwrite"),
           (0x20, "named data extend"), (0x40, "named data truncation"), (0x100, "file create"),
           (0x200, "file delete"), (0x400, "EA change"), (0x800, "security change"), (0x1000, "rename old name"),
           (0x2000, "rename new name"), (0x4000, "indexable change"), (0x8000, "basic info change"),
           (0x10000, "hard link change"), (0x20000, "compression change"), (0x40000, "encryption change"),
           (0x80000, "object id change"), (0x100000, "reparse point change"), (0x200000, "stream change"),
           (0x80000000, "close")]
KEEP = 0x100 | 0x200 | 0x1000 | 0x2000


def usn(opener, name: str, size: int, limit: int, max_text: int) -> dict:
    arts = Capped(min(limit, 50_000))
    counts = collections.Counter()
    lines = []
    total = 0
    first = last = None
    pending_old = {}
    chunk = 4 << 20
    with opener() as f:
        carry = b""
        pos = 0
        while True:
            b = f.read(chunk)
            if not b:
                break
            pos += len(b)
            if not carry and not b.strip(b"\0"):
                continue    # sparse / zeroed region
            buf = carry + b
            off = 0
            n = len(buf)
            while off + 60 <= n:
                rl = struct.unpack_from("<I", buf, off)[0]
                if rl == 0:
                    # skip zero padding (records are 8-byte aligned)
                    rest = buf[off:]
                    skipped = len(rest) - len(rest.lstrip(b"\0"))
                    off += max(8, (skipped // 8) * 8)
                    continue
                maj = struct.unpack_from("<H", buf, off + 4)[0]
                if rl < 60 or rl > 4096 or maj not in (2, 3):
                    off += 8
                    continue
                if off + rl > n:
                    break
                r = buf[off:off + rl]
                if maj == 2:
                    fref, pref = struct.unpack_from("<QQ", r, 8)
                    usn_, ts_raw, reason, _src, _sec, attrs, nl, no = struct.unpack_from("<qQIIIIHH", r, 24)
                    fe, fs, pe, ps = fref & 0xFFFFFFFFFFFF, fref >> 48, pref & 0xFFFFFFFFFFFF, pref >> 48
                else:
                    if rl < 76:
                        off += 8
                        continue
                    fe = int.from_bytes(r[8:14], "little")
                    fs = int.from_bytes(r[14:16], "little")
                    pe = int.from_bytes(r[24:30], "little")
                    ps = int.from_bytes(r[30:32], "little")
                    usn_, ts_raw, reason, _src, _sec, attrs, nl, no = struct.unpack_from("<qQIIIIHH", r, 40)
                if no + nl > rl:
                    off += 8
                    continue
                fname = r[no:no + nl].decode("utf-16-le", "replace")
                ts = filetime(ts_raw)
                total += 1
                if ts:
                    first = ts if first is None else min(first, ts)
                    last = ts if last is None else max(last, ts)
                for bit, lbl in REASONS:
                    if reason & bit:
                        counts[lbl] += 1
                if reason & 0x80000000 and reason & KEEP:
                    if reason & 0x200:
                        act = "deleted"
                    elif reason & 0x2000:
                        act = "renamed"
                    elif reason & 0x100:
                        act = "created"
                    else:
                        act = "renamed"
                    d = {"file_name": fname, "action": act, "mft_entry": fe, "mft_sequence": fs, "parent_entry": pe,
                         "parent_sequence": ps, "usn": usn_, "reasons": [lbl for bit, lbl in REASONS if reason & bit],
                         "attributes": attrs, "directory": bool(attrs & 0x10) or None}
                    if act == "renamed" and fe in pending_old:
                        d["old_name"] = pending_old.pop(fe)
                    arts.add(art("win.usn", ts, f"File {act} (USN journal): {fname}"
                                 + (f" (was {d['old_name']})" if d.get("old_name") else ""),
                                 d, f"usn:{name}:{usn_}", "usnjrnl"))
                    if sum(len(x) for x in lines) < max_text:
                        lines.append(f"{iso(ts)} {act} {fname}")
                elif reason & 0x1000:
                    pending_old[fe] = fname
                    if len(pending_old) > 100000:
                        pending_old.clear()
                off += (rl + 7) & ~7
            carry = buf[off:] if off < n else b""
            if len(carry) > 8192:
                carry = b""
    meta = {"windows_artifact": "usnjrnl", "usn_records": total, "usn_first": iso(first), "usn_last": iso(last),
            "usn_reason_counts": dict(counts.most_common()), "usn_stored": len(arts.items),
            "usn_not_stored": arts.dropped or None,
            "support_note": "USN journal summarised: create / delete / rename records (at close) are stored as "
                            "artifacts (capped); every reason is counted in meta.usn_reason_counts."}
    return {"artifacts": arts.items, "text": f"USN change journal {name}: {total} records\n" + "\n".join(lines),
            "meta": meta, "doc_time": first}


# ======================================================================= $LogFile
def logfile(opener, name: str, size: int) -> dict:
    rstr = rcrd = other = 0
    lsns = []
    with opener() as f:
        page = 0
        while page < 1_000_000:
            b = f.read(4096)
            if len(b) < 8:
                break
            sig = b[:4]
            if sig == b"RSTR" or sig == b"CHKD":
                rstr += 1
                if len(b) >= 0x30 and len(lsns) < 4:
                    lsns.append(struct.unpack_from("<Q", b, 0x08)[0])
            elif sig == b"RCRD":
                rcrd += 1
            else:
                other += 1
            page += 1
    meta = {"windows_artifact": "logfile", "logfile_restart_pages": rstr, "logfile_record_pages": rcrd,
            "logfile_other_pages": other, "logfile_size": size,
            "support_note": "NTFS $LogFile: summary only (page counts); transaction records are not decoded."}
    return {"artifacts": [], "text": f"NTFS $LogFile {name}: {rstr} restart pages, {rcrd} record pages, "
                                     f"{other} other pages", "meta": meta}
