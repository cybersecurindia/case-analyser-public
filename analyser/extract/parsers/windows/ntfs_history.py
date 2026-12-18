"""NTFS change history (deleted-file evidence): $LogFile transaction records and $I30 index slack.

$LogFile (``logfile``): restart area (current LSN, log clients, page sizes) + every RCRD page (update-sequence fixups
applied) walked record by record; a record is accepted only when its LSN maps back to the file offset it was found at
(LSN -> offset with the restart area's sequence-number bits). From the NTFS client records we keep the operations
that carry a file name:

  AddIndexEntryRoot / AddIndexEntryAllocation (0x0C / 0x0E)        redo = directory index entry ($FILE_NAME)
  DeleteIndexEntryRoot / DeleteIndexEntryAllocation (0x0D / 0x0F)  undo = the removed index entry
  InitializeFileRecordSegment (0x02)                                redo = new MFT record (its $FILE_NAME)
  DeallocateFileRecordSegment (0x03)                                undo = the released MFT record

-> artifacts ``fs.logfile`` (operation, file name, MFT entry / sequence, parent reference, $FILE_NAME times, LSN,
transaction id). The log holds no wall-clock time per record: the artifact time is the newest $FILE_NAME time in
the record (``data.time_basis`` says so).

$I30 index slack (``i30_slack`` / ``i30_slack_volume``): INDX buffers of directory indexes ($INDEX_ALLOCATION:$I30,
read through the directory's own MFT record and data runs) are checked between the used size and the allocated
size of each node; remnant $FILE_NAME keys there are names of files that WERE in the directory (deleted / renamed /
moved) -> artifacts ``fs.i30_slack``.
"""
from __future__ import annotations

import struct
from typing import Iterator, Optional

from ._common import Capped, art, filetime, iso

_FT_LO = 94354848000000000       # 1900-01-01 .. sanity window for FILETIMEs (anything else = not a $FILE_NAME)
_FT_HI = 157766400000000000      # 2100-01-01
_REF = (1 << 48) - 1
OPS = {0x02: "InitializeFileRecordSegment", 0x03: "DeallocateFileRecordSegment", 0x0C: "AddIndexEntryRoot",
       0x0D: "DeleteIndexEntryRoot", 0x0E: "AddIndexEntryAllocation", 0x0F: "DeleteIndexEntryAllocation"}
ACTION = {0x02: "MFT record initialised (file / folder created)", 0x03: "MFT record released (file / folder deleted)",
          0x0C: "name added to a folder index", 0x0E: "name added to a folder index",
          0x0D: "name removed from a folder index", 0x0F: "name removed from a folder index"}


# ======================================================================= shared structures
def fixup(buf: bytes, sector: int = 512) -> Optional[bytes]:
    """Apply the update sequence array of a multi-sector record (FILE / INDX / RCRD / RSTR); None if torn."""
    if len(buf) < 8:
        return None
    uo, uc = struct.unpack_from("<HH", buf, 4)
    if uc < 2 or uo + 2 * uc > len(buf) or (uc - 1) * sector > len(buf):
        return None
    b = bytearray(buf)
    usn = b[uo:uo + 2]
    for i in range(1, uc):
        e = i * sector - 2
        if b[e:e + 2] != usn:
            return None
        b[e:e + 2] = b[uo + 2 * i:uo + 2 * i + 2]
    return bytes(b)


def _ft(v: int) -> bool:
    return v == 0 or _FT_LO <= v <= _FT_HI


def parse_fn(b: bytes, i: int = 0) -> Optional[dict]:
    """$FILE_NAME value at b[i:] (strict plausibility checks) or None."""
    if i + 66 > len(b):
        return None
    pref = struct.unpack_from("<Q", b, i)[0]
    times = struct.unpack_from("<QQQQ", b, i + 8)
    alloc, real, flags, _rep = struct.unpack_from("<QQII", b, i + 40)
    nl, ns = b[i + 64], b[i + 65]
    if not nl or ns > 3 or i + 66 + 2 * nl > len(b) or not all(_ft(t) for t in times) or not any(times):
        return None
    if (alloc and real > alloc + (1 << 20)) or real > 1 << 48 or flags & ~0x30007FFF:
        return None
    try:
        name = b[i + 66:i + 66 + 2 * nl].decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    if any(ord(c) < 32 for c in name) or "/" in name:
        return None
    return {"name": name, "namespace": ("POSIX", "Win32", "DOS", "Win32+DOS")[ns], "parent_entry": pref & _REF,
            "parent_sequence": pref >> 48, "fn_created": filetime(times[0]), "fn_modified": filetime(times[1]),
            "fn_mft_changed": filetime(times[2]), "fn_accessed": filetime(times[3]), "allocated_size": alloc,
            "size": real, "flags": flags, "directory": bool(flags & 0x10000000) or None, "_len": 66 + 2 * nl}


def parse_index_entry(b: bytes, i: int = 0) -> Optional[dict]:
    if i + 16 > len(b):
        return None
    fref, elen, klen, _fl = struct.unpack_from("<QHHI", b, i)
    if klen < 66 or elen < 16 + klen:
        return None
    fn = parse_fn(b, i + 16)
    if fn is None:
        return None
    fn.update(mft_entry=fref & _REF, mft_sequence=fref >> 48)
    return fn


def fn_from_file_record(rec: bytes) -> tuple[Optional[dict], Optional[int]]:
    """(best $FILE_NAME, MFT record number) of a FILE record (fixups already applied or not needed)."""
    if len(rec) < 48 or rec[:4] not in (b"FILE", b"BAAD"):
        return None, None
    first = struct.unpack_from("<H", rec, 0x14)[0]
    recno = struct.unpack_from("<I", rec, 0x2C)[0] if first >= 0x30 else None
    p = first
    best = None
    while p + 16 <= len(rec):
        typ, ln = struct.unpack_from("<II", rec, p)
        if typ == 0xFFFFFFFF or ln < 16 or p + ln > len(rec):
            break
        if typ == 0x30 and rec[p + 8] == 0:
            vl, vo = struct.unpack_from("<IH", rec, p + 0x10)
            fn = parse_fn(rec[p + vo:p + vo + vl])
            if fn and (best is None or fn["namespace"] != "DOS"):
                best = fn
        p += ln
    return best, recno


def _newest(fn: dict) -> Optional[float]:
    ts = [fn.get(k) for k in ("fn_created", "fn_modified", "fn_mft_changed", "fn_accessed")]
    ts = [t for t in ts if t]
    return max(ts) if ts else None


# ======================================================================= $LogFile
def _restart(page: bytes) -> dict:
    b = fixup(page) or page
    out = {"chkdsk_lsn": struct.unpack_from("<Q", b, 8)[0], "system_page_size": struct.unpack_from("<I", b, 0x10)[0],
           "log_page_size": struct.unpack_from("<I", b, 0x14)[0]}
    ra = struct.unpack_from("<H", b, 0x18)[0]
    if ra + 0x30 <= len(b):
        cur, nclients, _free, _inuse, flags, seqbits, _ralen, caoff, fsize, _lld, rhl, pdo = \
            struct.unpack_from("<QHHHHIHHQIHH", b, ra)
        out.update(current_lsn=cur, log_clients=nclients, flags=flags, seq_number_bits=seqbits, file_size=fsize,
                   record_header_length=rhl, page_data_offset=pdo, clean=bool(flags & 2))
        cl = ra + caoff
        if cl + 0x20 <= len(b):
            nlen = struct.unpack_from("<I", b, cl + 0x1C)[0]
            out["client"] = b[cl + 0x20:cl + 0x20 + min(nlen, 64)].decode("utf-16-le", "replace")
    return out


def logfile(opener, name: str, size: int, limit: int = 50_000) -> dict:
    arts = Capped(min(limit, 50_000))
    with opener() as f:
        data = f.read(min(size or (256 << 20), 256 << 20))
    if len(data) < 8192 or data[:4] not in (b"RSTR", b"CHKD"):
        return {"artifacts": [], "text": "", "meta": {"windows_artifact": "logfile", "logfile_error": "no restart page"}}
    rs = _restart(data[:4096])
    ps = rs.get("log_page_size") or 4096
    if ps not in (4096, 8192, 16384, 65536):
        ps = 4096
    pdo = rs.get("page_data_offset") or 0x40
    seqbits = rs.get("seq_number_bits") or 0
    fsize = len(data)

    def lsn_off(lsn: int) -> int:
        return ((lsn << seqbits) & 0xFFFFFFFFFFFFFFFF) >> (seqbits - 3) if seqbits > 3 else -1

    pages: dict[int, bytes] = {}
    counts = {"rstr": 0, "rcrd": 0, "other": 0, "torn": 0}
    for po in range(0, fsize - ps + 1, ps):
        sig = data[po:po + 4]
        if sig in (b"RSTR", b"CHKD"):
            counts["rstr"] += 1
        elif sig == b"RCRD":
            p = fixup(data[po:po + ps])
            if p is None:
                counts["torn"] += 1
                continue
            counts["rcrd"] += 1
            pages[po] = p
        else:
            counts["other"] += 1
    order = sorted(pages)
    stream = bytearray()
    starts: list[tuple[int, int]] = []       # (stream position, file offset of that byte)
    for po in order:
        starts.append((len(stream), po + pdo))
        stream += pages[po][pdo:]

    def file_off(sp: int) -> int:
        lo, hi = 0, len(starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if starts[mid][0] <= sp:
                lo = mid
            else:
                hi = mid - 1
        return starts[lo][1] + (sp - starts[lo][0])

    seen = set()
    nrec = ops = 0
    lines = []
    sp = 0
    n = len(stream)
    while sp + 0x30 <= n:
        this_lsn, _prev, _undo_next, clen, _cli, rtype, txid, rflags = struct.unpack_from("<QQQIIIIH", stream, sp)
        ok = this_lsn and rtype in (1, 2) and 0 < clen < 1 << 20 and sp + 0x30 + clen <= n
        if ok and seqbits > 3:
            ok = lsn_off(this_lsn) == file_off(sp)
        if not ok:
            sp = (sp + 8) & ~7
            continue
        nrec += 1
        body = bytes(stream[sp + 0x30:sp + 0x30 + clen])
        sp += (0x30 + clen + 7) & ~7
        if this_lsn in seen or rtype != 1 or len(body) < 0x20:
            continue
        seen.add(this_lsn)
        redo, undo, ro, rl, uo, ul, _ta, _lcn, _rec_off, _attr_off, cbo, _r, vcn = \
            struct.unpack_from("<HHHHHHHHHHHHQ", body, 0)
        rec = None
        if redo in (0x0C, 0x0E):
            rec = parse_index_entry(body[ro:ro + rl])
        elif redo in (0x0D, 0x0F):
            rec = parse_index_entry(body[uo:uo + ul])
        elif redo == 0x02:
            fn, recno = fn_from_file_record(body[ro:ro + rl])
            if fn:
                rec = {**fn, "mft_entry": recno}
        elif redo == 0x03:
            fn, recno = fn_from_file_record(body[uo:uo + ul])
            if fn:
                rec = {**fn, "mft_entry": recno}
        if rec is None:
            continue
        ops += 1
        rec.pop("_len", None)
        d = {**rec, "operation": OPS.get(redo), "action": ACTION.get(redo), "lsn": this_lsn,
             "transaction_id": txid, "target_vcn": vcn, "cluster_block_offset": cbo,
             "time_basis": "newest $FILE_NAME time inside the log record (the log stores no operation time)"}
        ts = _newest(rec)
        arts.add(art("fs.logfile", ts, f"$LogFile: {ACTION.get(redo)}: {rec['name']}", d,
                     f"logfile:{name}:lsn={this_lsn}", "logfile"))
        if len(lines) < 100_000:
            lines.append(f"{iso(ts)} lsn {this_lsn} {OPS.get(redo)} {rec['name']}")
    meta = {"windows_artifact": "logfile", "logfile_restart": rs, "logfile_restart_pages": counts["rstr"],
            "logfile_record_pages": counts["rcrd"], "logfile_torn_pages": counts["torn"],
            "logfile_other_pages": counts["other"], "logfile_records": nrec, "logfile_name_operations": ops,
            "logfile_size": size, "artifacts_dropped": arts.dropped or None,
            "support_note": "NTFS $LogFile: restart area decoded; log records validated by LSN position; file-name "
                            "bearing operations (index entry add / delete, MFT record initialise / release) stored "
                            "as fs.logfile artifacts. Other operations are counted only."}
    text = (f"NTFS $LogFile {name}: {counts['rcrd']} record pages, {nrec} log records, {ops} file-name operations\n"
            + "\n".join(lines))
    return {"artifacts": arts.items, "text": text, "meta": meta}


# ======================================================================= $I30 slack
def indx_scan(buf: bytes, rec_size: int = 4096) -> tuple[set, list[tuple[int, dict]]]:
    """(live (name, parent entry) keys, [(offset in buf, $FILE_NAME entry)] in node slack) of the INDX records of buf."""
    live: set = set()
    slack: list = []
    for ro in range(0, len(buf) - rec_size + 1, rec_size):
        raw = buf[ro:ro + rec_size]
        if raw[:4] != b"INDX":
            continue
        b = fixup(raw)
        if b is None:
            continue
        eo, used, alloc = struct.unpack_from("<III", b, 0x18)
        s, e = 0x18 + used, min(0x18 + alloc, len(b))
        p = 0x18 + eo
        while p + 16 <= s:                                   # entries still in the index
            elen = struct.unpack_from("<H", b, p + 8)[0]
            if elen < 16:
                break
            fn = parse_index_entry(b, p)
            if fn:
                live.add((fn["name"], fn["parent_entry"]))
            p += elen
        q = (s + 7) & ~7
        while q + 66 <= e:
            fn = parse_fn(b, q)
            if fn is None:
                q += 8
                continue
            ln = fn.pop("_len")
            if q - 16 >= 0x18 + eo:
                fref = struct.unpack_from("<Q", b, q - 16)[0]
                me, ms = fref & _REF, fref >> 48
                if 0 < me < 1 << 40 and ms:
                    fn.update(mft_entry=me, mft_sequence=ms)
            slack.append((ro + q, fn))
            q += (ln + 7) & ~7
    return live, slack


def indx_slack(buf: bytes, rec_size: int = 4096, live: set | None = None) -> list[tuple[int, dict]]:
    """Remnant entries in node slack that are NOT live anywhere in the same index (node splits copy live entries
    and leave stale copies behind: those are not reported), one per (name, parent entry)."""
    live0, slack = indx_scan(buf, rec_size)
    live = live0 | (live or set())
    out, seen = [], set()
    for o, fn in slack:
        k = (fn["name"], fn["parent_entry"])
        if k in live or k in seen:
            continue
        seen.add(k)
        out.append((o, fn))
    return out


def _runs(rec: bytes, p: int) -> list[tuple[int, int]]:
    """(lcn, clusters) data runs of a non-resident attribute at rec[p:] (sparse runs -> lcn None)."""
    off = struct.unpack_from("<H", rec, p + 0x20)[0]
    i = p + off
    out = []
    lcn = 0
    while i < len(rec) and rec[i]:
        h = rec[i]
        ln_sz, off_sz = h & 15, h >> 4
        i += 1
        n = int.from_bytes(rec[i:i + ln_sz], "little")
        i += ln_sz
        if off_sz:
            lcn += int.from_bytes(rec[i:i + off_sz], "little", signed=True)
            out.append((lcn, n))
        else:
            out.append((None, n))
        i += off_sz
    return out


def i30_slack_volume(fs, cancel=None, max_dirs: int = 2_000_000) -> Iterator[tuple[str, int, list]]:
    """For an NTFS FileSystem (analyser.image.filesystems.ntfs): (directory path, MFT entry, [(media-relative
    volume offset, entry)]) for every allocated directory with remnant $I30 entries."""
    vol = fs.volume
    cs = fs.cluster_size
    rs = fs.info.get("mft_entry_size") or 1024
    try:
        mft = fs.open_key({"mft": 0, "seq": None})
    except Exception:  # noqa: BLE001
        return
    def dirs():
        yield "/", 5                                    # the root folder is not listed by walk()
        for n, fe in enumerate(fs.walk(include_deleted=False)):
            if n > max_dirs or (cancel is not None and n % 512 == 0 and cancel()):
                return
            if fe.is_dir and not fe.virtual and fe.ids.get("mft_entry") is not None:
                yield fe.path, fe.ids["mft_entry"]

    for path, me in dirs():
        mft.seek(me * rs)
        rec = fixup(mft.read(rs))
        if rec is None or rec[:4] != b"FILE":
            continue
        p = struct.unpack_from("<H", rec, 0x14)[0]
        runs = None
        root_live: set = set()
        while p + 16 <= len(rec):
            typ, ln = struct.unpack_from("<II", rec, p)
            if typ == 0xFFFFFFFF or ln < 16 or p + ln > len(rec):
                break
            if typ == 0x90 and rec[p + 8] == 0:            # $INDEX_ROOT: B-tree keys kept in the MFT record
                vl, vo = struct.unpack_from("<IH", rec, p + 0x10)
                v = rec[p + vo:p + vo + vl]
                if len(v) >= 32:
                    eo, used = struct.unpack_from("<II", v, 0x10)
                    q = 0x10 + eo
                    while q + 16 <= min(len(v), 0x10 + used):
                        elen = struct.unpack_from("<H", v, q + 8)[0]
                        if elen < 16:
                            break
                        fn = parse_index_entry(v, q)
                        if fn:
                            root_live.add((fn["name"], fn["parent_entry"]))
                        q += elen
            if typ == 0xA0 and rec[p + 8] == 1:
                nl, no = rec[p + 9], struct.unpack_from("<H", rec, p + 10)[0]
                if rec[p + no:p + no + 2 * nl].decode("utf-16-le", "replace") == "$I30":
                    runs = _runs(rec, p)
                    break
            p += ln
        if not runs:
            continue                                  # small folder: index in $INDEX_ROOT only (no slack nodes)
        parts = []
        for lcn, cnt in runs:
            if lcn is not None and cnt > 0:
                parts.append((lcn * cs, vol.read(lcn * cs, cnt * cs)))
        buf = b"".join(x[1] for x in parts)
        found = []
        for o, fn in indx_slack(buf, live=root_live):
            acc = 0
            for base, blob in parts:                      # buffer offset -> volume offset
                if o < acc + len(blob):
                    found.append((base + o - acc, fn))
                    break
                acc += len(blob)
        if found:
            yield path, me, found


def i30_artifacts(dir_path: str, entries: list, vol_label: str) -> list[dict]:
    out = []
    for voff, fn in entries:
        d = {**fn, "folder": dir_path, "volume_offset": voff,
             "note": "name found in the slack of the folder's $I30 index: the file was in this folder earlier "
                     "(deleted, renamed or moved); times are the $FILE_NAME times recorded then"}
        out.append(art("fs.i30_slack", _newest(fn), f"$I30 slack: {fn['name']} (was in {dir_path})", d,
                       f"i30:{vol_label}:{voff}", "i30_slack"))
    return out
